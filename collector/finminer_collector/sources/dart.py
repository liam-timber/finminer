"""Open DART 클라이언트 (#125). 조회 전용 경로만 허용한다.

- 인증: 쿼리 crtfc_key (로그에서는 마스킹, log.py)
- JSON 응답의 status: "000" 정상, "013" 데이터 없음, "020" 요청 제한 초과, "010"·"011" 키 오류, "800" 점검
  (확인 필요: 전체 목록은 DART 개발가이드)
- 호출 한도: 일 2만 건 안팎으로 알려져 있다 (확인 필요). 분당 한도도 있을 수 있어 초당 5건으로 보수적으로 둔다
- 일시 오류(5xx·연결 오류)는 같은 출처로 몇 번 재시도한다. 제한 초과(020)·키 오류는 재시도하지 않고 멈춘다
"""

from __future__ import annotations

import io
import logging
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
import redis

from ..config import Settings
from ..ratelimit import RateLimit
from .base import SourceAdapter

log = logging.getLogger(__name__)

BASE_URL = "https://opendart.fss.or.kr/api"
OK = "000"
NO_DATA = "013"
RETRYABLE_HTTP = {500, 502, 503, 504}
MAX_ATTEMPTS = 4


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
    RATE_LIMIT = RateLimit(capacity=1, refill_per_sec=5)
    ALLOWED_PATHS = frozenset({"/corpCode.xml", "/company.json"})

    def __init__(self, redis_client: redis.Redis, settings: Settings, http: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if settings.dart_api_key is None or not settings.dart_api_key.get_secret_value():
            raise RuntimeError("DART_API_KEY가 없습니다 (.env)")
        self._key = settings.dart_api_key.get_secret_value()
        self._sleep = sleep
        super().__init__(redis_client,
                         http or httpx.Client(base_url=BASE_URL, timeout=httpx.Timeout(60.0, connect=10.0)))

    def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return self.get(path, params={"crtfc_key": self._key, **(params or {})})
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                retryable = isinstance(e, httpx.TransportError) or e.response.status_code in RETRYABLE_HTTP
                if not retryable or attempt == MAX_ATTEMPTS:
                    raise
                delay = 2 ** attempt
                log.warning("DART %s 일시 오류, %d초 뒤 재시도 (%d/%d): %s", path, delay, attempt, MAX_ATTEMPTS,
                            type(e).__name__, extra={"event": "dart_retry", "delay_sec": delay,
                                                     "retry_attempt": attempt})
                self._sleep(delay)
        raise AssertionError("unreachable")

    def corp_codes(self) -> list[CorpCode]:
        """전체 회사 목록 (수만 개, 호출 1번)."""
        return parse_corp_codes(self._get("/corpCode.xml").content)

    def company(self, corp_code: str) -> dict[str, Any] | None:
        """기업개황. 데이터가 없으면 None."""
        body = self._get("/company.json", {"corp_code": corp_code}).json()
        status = body.get("status")
        if status == NO_DATA:
            return None
        if status != OK:
            raise DartApiError("/company.json", status, body.get("message"))
        return body
