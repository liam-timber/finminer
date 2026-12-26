"""Open DART 클라이언트 (#125). 조회 전용 경로만 허용한다.

- 인증: 쿼리 crtfc_key (로그에서는 마스킹, log.py)
- JSON 응답의 status: "000" 정상, "013" 데이터 없음, "020" 요청 제한 초과, "010"·"011" 키 오류, "800" 점검
  (확인 필요: 전체 목록은 DART 개발가이드)
- 호출 한도: 하루 4만 건 (사용자 확인, 정확한 기준은 확인 필요). 초당 5건·워커 3개로 돌렸더니 연결 시간 초과가
  쏟아져(12/26, 1시간에 257개 회사) 초당 2건으로 낮췄다 (#135). DART가 IP 접속을 일시 제한한 것으로 보인다 (확인 필요)
- 하루 호출 예산(dart_daily_budget, 기본 35,000): Redis rate:dart:daily:<KST 날짜>로 세고, 넘거나 DART가 020(요청 제한
  초과)을 주면 DartBudgetExceeded(DeferJob) → 작업을 실패로 치지 않고 다음 날 06:10(KST)으로 미룬다
- 일시 오류(5xx·연결 오류)는 같은 출처로 최대 6번 재시도한다 (2·4·8·16·32초). 키 오류는 재시도하지 않는다
"""

from __future__ import annotations

import io
import logging
import time
from datetime import datetime
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import redis

from ..config import Settings
from ..jobqueue import KST, DeferJob, seconds_until_kst
from ..ratelimit import RateLimit
from .base import SourceAdapter

log = logging.getLogger(__name__)

BASE_URL = "https://opendart.fss.or.kr/api"
OK = "000"
NO_DATA = "013"
OVER_LIMIT = "020"
RETRYABLE_HTTP = {500, 502, 503, 504}
MAX_ATTEMPTS = 6
MAX_RETRY_DELAY_SEC = 60
RESUME_HOUR, RESUME_MINUTE = 6, 10   # 예산 초과 시 다시 시작할 KST 시각 (VM이 06:00에 켜짐)
DAILY_KEY = "rate:dart:daily:{day}"
PAGE_COUNT = 100   # 공시검색 한 페이지 최대 건수


class DartBudgetExceeded(DeferJob):
    def __init__(self, reason: str) -> None:
        super().__init__(reason, seconds_until_kst(RESUME_HOUR, RESUME_MINUTE))


def check_status(path: str, status: str | None, message: str | None) -> None:
    if status == OVER_LIMIT:
        raise DartBudgetExceeded(f"DART {path} 요청 제한 초과 (020): {message}")


class DartApiError(RuntimeError):
    def __init__(self, path: str, status: str | None, message: str | None) -> None:
        super().__init__(f"DART {path}: {status} {message}")
        self.status = status


@dataclass(frozen=True)
class CorpCode:
    corp_code: str
    corp_name: str
    corp_eng_name: str | None
    stock_code: str | None   # 상장 보통주 6자리. 비상장·폐지는 비어 있음
    modify_date: str | None


def parse_corp_codes(content: bytes) -> list[CorpCode]:
    """corpCode.xml 응답(zip 안의 CORPCODE.xml)을 읽는다. zip이 아니면 오류 XML로 보고 내용을 알린다."""
    if not zipfile.is_zipfile(io.BytesIO(content)):
        root = ET.fromstring(content)
        check_status("/corpCode.xml", root.findtext("status"), root.findtext("message"))
        raise DartApiError("/corpCode.xml", root.findtext("status"), root.findtext("message"))
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".xml"))
        root = ET.fromstring(z.read(name))
    out = []
    for item in root.iter("list"):
        def text(tag: str, item=item) -> str | None:
            v = (item.findtext(tag) or "").strip()
            return v or None
        code = text("corp_code")
        if code:
            out.append(CorpCode(code, text("corp_name") or "", text("corp_eng_name"), text("stock_code"),
                                text("modify_date")))
    return out


class DartClient(SourceAdapter):
    SOURCE = "DART"
    BASE_URL = BASE_URL
    RATE_LIMIT = RateLimit(capacity=1, refill_per_sec=2)
    ALLOWED_PATHS = frozenset({"/corpCode.xml", "/company.json", "/list.json"})

    def __init__(self, redis_client: redis.Redis, settings: Settings, http: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if settings.dart_api_key is None or not settings.dart_api_key.get_secret_value():
            raise RuntimeError("DART_API_KEY가 없습니다 (.env)")
        self._key = settings.dart_api_key.get_secret_value()
        self._sleep = sleep
        self._redis = redis_client
        self._budget = settings.dart_daily_budget
        super().__init__(redis_client,
                         http or httpx.Client(base_url=BASE_URL, timeout=httpx.Timeout(60.0, connect=30.0)))

    def _spend(self) -> None:
        """하루 호출 수를 하나 늘리고, 예산을 넘었으면 미룬다. 실패한 시도도 DART 호출이라 센다."""
        key = DAILY_KEY.format(day=datetime.now(KST).strftime("%Y%m%d"))
        used = self._redis.incr(key)
        if used == 1:
            self._redis.expire(key, 2 * 86400)
        if used > self._budget:
            raise DartBudgetExceeded(f"DART 하루 호출 예산 {self._budget}건 초과")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._spend()
            try:
                return self.get(path, params={"crtfc_key": self._key, **(params or {})})
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                retryable = isinstance(e, httpx.TransportError) or e.response.status_code in RETRYABLE_HTTP
                if not retryable or attempt == MAX_ATTEMPTS:
                    raise
                delay = min(2 ** attempt, MAX_RETRY_DELAY_SEC)
                log.warning("DART %s 일시 오류, %d초 뒤 재시도 (%d/%d): %s", path, delay, attempt, MAX_ATTEMPTS,
                            type(e).__name__, extra={"event": "dart_retry", "delay_sec": delay,
                                                     "retry_attempt": attempt})
                self._sleep(delay)
        raise AssertionError("unreachable")

    def corp_codes(self) -> list[CorpCode]:
        """전체 회사 목록 (수만 개, 호출 1번)."""
        return parse_corp_codes(self._get("/corpCode.xml").content)

    def disclosures(self, bgn_de: str, end_de: str, *, corp_code: str | None = None,
                    corp_cls: str | None = None) -> Iterator[dict[str, Any]]:
        """공시검색 (#16). 원본·정정본 모두 (last_reprt_at=N), 페이지당 100건씩 끝까지.
        회사를 지정하지 않으면 검색 기간이 3개월로 제한되는 것으로 알려져 있다 (확인 필요). 데이터가 없으면 빈 결과."""
        page = 1
        while True:
            params = {"bgn_de": bgn_de, "end_de": end_de, "last_reprt_at": "N", "page_no": page, "page_count": PAGE_COUNT}
            if corp_code:
                params["corp_code"] = corp_code
            if corp_cls:
                params["corp_cls"] = corp_cls
            body = self._get("/list.json", params).json()
            status = body.get("status")
            if status == NO_DATA:
                return
            check_status("/list.json", status, body.get("message"))
            if status != OK:
                raise DartApiError("/list.json", status, body.get("message"))
            yield from body.get("list") or []
            if page >= int(body.get("total_page") or 1):
                return
            page += 1

    def company(self, corp_code: str) -> dict[str, Any] | None:
        """기업개황. 데이터가 없으면 None."""
        body = self._get("/company.json", {"corp_code": corp_code}).json()
        status = body.get("status")
        if status == NO_DATA:
            return None
        check_status("/company.json", status, body.get("message"))
        if status != OK:
            raise DartApiError("/company.json", status, body.get("message"))
        return body
