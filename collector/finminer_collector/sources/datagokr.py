"""공공데이터포털(data.go.kr) 클라이언트 (#18 배당, #149 공휴일, #185 주식시세). 조회 전용 경로만 허용한다.

- 인증: 쿼리 serviceKey (일반 인증키 Decoding 값, httpx가 인코딩). 로그에서는 마스킹 (log.py).
  옛 서비스(한국천문연구원 특일 정보)는 이름이 ServiceKey, JSON 요청이 _type=json (12/28 실호출로 확인)
- 응답: resultType=json이면 JSON. 인증·한도 오류는 JSON이 아니라 XML(OpenAPI_ServiceResponse)로 올 수 있다
  (확인 필요). 둘 다 읽어 결과 코드로 판단한다: "00" 정상, "22" 하루 호출 한도 초과 → 다음 날 06:10으로 미룸
- 하루 한도: 개발계정은 API(상세기능)마다 하루 1만 건 (포털 활용신청 화면 기준). 배당정보는 전체가 약 7만 건이고
  한 페이지에 1만 건씩 받아 하루 8번이면 끝나지만, 실수로 반복 호출해도 한도를 넘지 않게 Redis로 센다
- 일시 오류(연결 오류·5xx)는 같은 출처로 최대 6번 재시도 (2·4·8·16·32초)
- 이용 조건: 배당정보는 공공누리 제2유형 (출처 표시, 상업적 이용 금지), 주식시세정보는 제1유형 (출처 표시)
- 주식시세정보는 V3 경로만 된다 (12/30 실호출: V1·V2 경로는 "서비스 없음"·"등록되지 않은 서비스키")
"""

from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
import redis

from ..config import Settings
from ..jobqueue import KST, DeferJob, seconds_until_kst
from ..ratelimit import RateLimit
from .base import SourceAdapter

log = logging.getLogger(__name__)

BASE_URL = "https://apis.data.go.kr"
DIVIDEND_PATH = "/1160100/GetStocDiviInfoService_V2/getDiviInfo_V2"   # 금융위원회_주식배당정보 > 배당정보조회
HOLIDAY_PATH = "/B090041/openapi/service/SpcdeInfoService/getRestDeInfo"  # 한국천문연구원_특일 정보 > 공휴일
STOCK_PRICE_PATH = "/1160100/GetStockSecuritiesInfoService_V3/getStockPriceInfo_V3"  # 금융위원회_주식시세정보 > 주식시세
OK = "00"
OVER_LIMIT = "22"            # LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR
PAGE_ROWS = 10_000           # 한 페이지 최대 건수 (12/27 실호출로 1만 건 확인)
DAILY_BUDGET = 9_000         # API마다 하루 1만 건보다 낮게
DAILY_KEY = "rate:datagokr:daily:{path}:{day}"
RETRYABLE_HTTP = {500, 502, 503, 504}
MAX_ATTEMPTS = 6
RESUME_HOUR, RESUME_MINUTE = 6, 10


class DataGoKrBudgetExceeded(DeferJob):
    def __init__(self, reason: str) -> None:
        super().__init__(reason, seconds_until_kst(RESUME_HOUR, RESUME_MINUTE))


class DataGoKrApiError(RuntimeError):
    def __init__(self, path: str, code: str | None, message: str | None) -> None:
        super().__init__(f"data.go.kr {path}: {code} {message}")
        self.code = code


def parse_body(path: str, response: httpx.Response) -> dict[str, Any]:
    """JSON 응답의 response.body. 결과 코드가 정상이 아니면 미룸 또는 오류."""
    try:
        data = response.json()["response"]
        code, message = data["header"].get("resultCode"), data["header"].get("resultMsg")
        body = data.get("body") or {}
    except (ValueError, KeyError, TypeError):
        code, message, body = _xml_error(response.text)
    if code == OVER_LIMIT:
        raise DataGoKrBudgetExceeded(f"data.go.kr {path} 하루 호출 한도 초과 ({code}): {message}")
    if code != OK:
        raise DataGoKrApiError(path, code, message)
    return body


def _xml_error(text: str) -> tuple[str | None, str | None, dict]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None, f"알 수 없는 응답: {text[:200]}", {}
    code = root.findtext(".//returnReasonCode") or root.findtext(".//resultCode")
    message = root.findtext(".//returnAuthMsg") or root.findtext(".//errMsg") or root.findtext(".//resultMsg")
    return code, message, {}


def items_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    items = (body.get("items") or {}).get("item") or []
    return items if isinstance(items, list) else [items]


class DataGoKrClient(SourceAdapter):
    SOURCE = "DATA_GO_KR"
    BASE_URL = BASE_URL
    RATE_LIMIT = RateLimit(capacity=1, refill_per_sec=1)
    ALLOWED_PATHS = frozenset({DIVIDEND_PATH, HOLIDAY_PATH, STOCK_PRICE_PATH})

    def __init__(self, redis_client: redis.Redis, settings: Settings, http: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        key = settings.data_go_kr_service_key
        if key is None or not key.get_secret_value():
            raise RuntimeError("DATA_GO_KR_SERVICE_KEY가 없습니다 (.env)")
        self._key = key.get_secret_value()
        self._redis = redis_client
        self._sleep = sleep
        super().__init__(redis_client, http or httpx.Client(base_url=BASE_URL, timeout=httpx.Timeout(180.0, connect=10.0)))

    def _spend(self, path: str) -> None:
        key = DAILY_KEY.format(path=path.rsplit("/", 1)[-1], day=datetime.now(KST).strftime("%Y%m%d"))
        used = self._redis.incr(key)
        if used == 1:
            self._redis.expire(key, 2 * 86400)
        if used > DAILY_BUDGET:
            raise DataGoKrBudgetExceeded(f"data.go.kr {path} 하루 호출 예산 {DAILY_BUDGET}건 초과")

    def _get(self, path: str, params: dict[str, Any], *, legacy: bool = False) -> dict[str, Any]:
        """legacy: 옛 서비스 형식 (ServiceKey, _type=json)"""
        auth = {"ServiceKey": self._key, "_type": "json"} if legacy else {"serviceKey": self._key, "resultType": "json"}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._spend(path)
            try:
                response = self.get(path, params={**auth, **params})
                return parse_body(path, response)
            except (httpx.TransportError, httpx.HTTPStatusError) as e:
                retryable = isinstance(e, httpx.TransportError) or e.response.status_code in RETRYABLE_HTTP
                if not retryable or attempt == MAX_ATTEMPTS:
                    raise
                delay = 2 ** attempt
                log.warning("data.go.kr %s 일시 오류, %d초 뒤 재시도 (%d/%d): %s", path, delay, attempt, MAX_ATTEMPTS,
                            type(e).__name__, extra={"event": "datagokr_retry", "delay_sec": delay,
                                                     "retry_attempt": attempt})
                self._sleep(delay)
        raise AssertionError("unreachable")

    def dividends(self) -> list[dict[str, Any]]:
        """배당정보 전체 (조건 없이, 페이지당 1만 건씩 끝까지). basDt는 결과를 거르지 않는다 (12/27 확인).
        받은 건수가 전체 건수와 다르면 (중간에 자료가 바뀌는 등) 일부만 저장하지 않게 오류로 본다."""
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            body = self._get(DIVIDEND_PATH, {"pageNo": page, "numOfRows": PAGE_ROWS})
            items = items_of(body)
            rows += items
            total = int(body.get("totalCount") or 0)
            if not items or len(rows) >= total:
                break
            page += 1
        if len(rows) != total:
            raise DataGoKrApiError(DIVIDEND_PATH, "COUNT", f"받은 {len(rows)}건 ≠ 전체 {total}건")
        return rows

    def holidays(self, year: int) -> list[dict[str, Any]]:
        """한 해의 공휴일 전체 (호출 1번, 한 해 약 20~30건). 연도만 넣으면 그해 전체가 온다 (12/28 확인).
        받은 건수가 전체 건수와 다르면 오류 (일부만 받고 나머지를 지우지 않게)."""
        body = self._get(HOLIDAY_PATH, {"solYear": year, "numOfRows": 100}, legacy=True)
        items = items_of(body)
        total = int(body.get("totalCount") or 0)
        if len(items) != total:
            raise DataGoKrApiError(HOLIDAY_PATH, "COUNT", f"{year}년 받은 {len(items)}건 ≠ 전체 {total}건")
        return items

    def stock_prices(self, day: str) -> list[dict[str, Any]]:
        """그날(YYYYMMDD) 전 종목 시세 (코스피·코스닥·코넥스, 약 2,500~2,900건 → 보통 호출 1번).
        거래일이 아니거나 아직 올라오지 않은 날은 빈 목록. 받은 건수가 전체 건수와 다르면 오류 (일부만 저장하지 않게)."""
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            body = self._get(STOCK_PRICE_PATH, {"basDt": day, "pageNo": page, "numOfRows": PAGE_ROWS})
            items = items_of(body)
            rows += items
            total = int(body.get("totalCount") or 0)
            if not items or len(rows) >= total:
                break
            page += 1
        if len(rows) != total:
            raise DataGoKrApiError(STOCK_PRICE_PATH, "COUNT", f"{day} 받은 {len(rows)}건 ≠ 전체 {total}건")
        return rows
