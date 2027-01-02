"""LS증권 Open API 어댑터.

- 토큰: /oauth2/token으로 발급해 Redis(token:ls)에 만료 전까지 두고 모든 워커가 함께 쓴다.
  동시에 여러 워커가 발급하지 않도록 잠금을 건다. 401이면 한 번 새로 발급해 다시 호출한다.
- 허용 TR: (경로, tr_cd) 쌍으로 등록한 조회 TR만 호출한다. 주문·정정·취소 경로는 요청 자체를 막는다 (#39).
- 호출 제한: TR마다 한도가 달라 rate:LS:<tr_cd>로 따로 센다. 한도는 LS TR 명세의 transactionPerSec 기준.
- 연속 조회: 응답 헤더 tr_cont=Y면 tr_cont_key로 다음 페이지를 받는다.
- 일시 오류 재시도: 타임아웃·연결 끊김, HTTP 3xx(점검·과부하 페이지로 돌려보냄, 예: 302 → /503.html)·429·5xx,
  깨진 응답, 호출 한도 초과 응답은 지수 백오프(+지터)로
  같은 요청을 다시 보낸다 (최대 RETRY_MAX_ATTEMPTS번). 재시도할 때도 호출 제한 버킷을 다시 거친다.
- 그 밖의 rsp_cd 오류(잘못된 요청 등)는 다시 보내도 같으므로 바로 LsApiError. 호출한 작업이 실패로 기록한다.

토큰 발급 요청 형식(grant_type, appkey, appsecretkey, scope=oob)은 LS 문서 기준으로 맞췄다 (실호출로 확인 필요).
"""

from __future__ import annotations

import logging
import random
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import redis

from ..config import Settings
from ..ratelimit import RateLimit, TokenBucket
from .base import ForbiddenEndpointError

log = logging.getLogger(__name__)

SOURCE = "LS"
TOKEN_KEY = "token:ls"
TOKEN_LOCK_KEY = "token:ls:lock"
TOKEN_PATH = "/oauth2/token"
TOKEN_REFRESH_MARGIN_SEC = 300
SUCCESS_CODE = "00000"

# 일시 오류 재시도. 2, 4, 8, 16, 32초(각각 50~100% 지터)를 기다리며 최대 6번 보낸다 (최대 약 1분 버팀).
# 서버 백필에서 LS가 HTTP 500을 15초 넘게 이어 준 적이 있어 늘렸다 (#95)
RETRY_MAX_ATTEMPTS = 6
RETRY_BASE_SEC = 2.0
RETRY_MAX_SEC = 60.0
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
# 호출 한도 초과 응답. LS 명세에 코드가 없어 메시지·코드로 판단한다.
# 실측 (#166): HTTP 500 + {"rsp_cd": "IGW00201", "rsp_msg": "호출 거래건수를 초과하였습니다."}
RATE_LIMITED_MSG = re.compile(r"초당|전송\s*건수|요청\s*건수|거래\s*건수|TPS", re.IGNORECASE)
RATE_LIMITED_CODES = frozenset({"IGW00201"})
# 공용 토큰을 "내가 쓴 토큰과 같을 때만" 지운다. 여러 워커가 동시에 실패해도 다른 워커가 방금 받은 새 토큰을 지우지 않게 (#126)
_DELETE_IF_EQUAL_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""
BODY_SUMMARY_LIMIT = 200


@dataclass(frozen=True)
class TrSpec:
    tr_cd: str
    path: str
    rate: RateLimit


# 조회 전용으로 확인한 TR만. 새 TR을 넣을 때는 주문·정정·취소 계열이 아닌지 명세로 확인한다
ALLOWED_TRS: dict[str, TrSpec] = {
    # LS 명세 transactionPerSec: t9945 2, t8410 1, t1717 1, t1305 1, t8429 1.
    # 네트워크 지연으로 서버에서 두 요청이 같은 1초에 잡히지 않게 한도의 90%로 둔다
    "t9945": TrSpec("t9945", "/stock/market-data", RateLimit(capacity=1, refill_per_sec=1.8)),  # 종목 마스터
    "t8410": TrSpec("t8410", "/stock/chart", RateLimit(capacity=1, refill_per_sec=0.9)),        # 일·주·월봉
    "t1717": TrSpec("t1717", "/stock/frgr-itt", RateLimit(capacity=1, refill_per_sec=0.9)),     # 투자자별 매매
    # t1305는 0.9건으로도 혼자 돌 때 15~30초에 한 번 한도 초과(IGW00201)가 나서 0.7건(약 1.43초 간격)으로 (#168)
    "t1305": TrSpec("t1305", "/stock/market-data", RateLimit(capacity=1, refill_per_sec=0.7)),  # 기간별주가 (기준가, #20)
    # t8429 명세 transactionPerSec 1. 지수 일봉 (#26)
    "t8429": TrSpec("t8429", "/indtp/chart", RateLimit(capacity=1, refill_per_sec=0.9)),          # 업종차트(일주월)
}


class LsApiError(RuntimeError):
    def __init__(self, tr_cd: str, rsp_cd: str | None, rsp_msg: str | None) -> None:
        super().__init__(f"{tr_cd}: {rsp_cd} {rsp_msg}")
        self.tr_cd = tr_cd
        self.rsp_cd = rsp_cd
        self.rsp_msg = rsp_msg


class LsConfigError(RuntimeError):
    pass


class _TokenExpired(Exception):
    def __init__(self, token: str) -> None:
        super().__init__("401")
        self.token = token


class LsRetryableError(RuntimeError):
    """다시 보내면 될 수 있는 오류 (재시도 한도를 넘기면 이 예외로 끝난다)."""


class _Http500(LsRetryableError):
    """HTTP 500. 무효가 된 토큰에도 LS가 401 대신 500을 줄 수 있어(#126 실측) 처음 한 번은 토큰을 새로 받는다."""

    def __init__(self, message: str, token: str) -> None:
        super().__init__(message)
        self.token = token


def _rate_limited_body(response: httpx.Response) -> str | None:
    """응답 본문이 호출 한도 초과면 그 내용 (아니면 None). HTTP 상태와 상관없이 본다 (#166: 500으로 온다)."""
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    code, msg = str(body.get("rsp_cd") or ""), str(body.get("rsp_msg") or "")
    if code in RATE_LIMITED_CODES or (msg and RATE_LIMITED_MSG.search(msg)):
        return f"{code} {msg}".strip()
    return None


def _body_summary(response: httpx.Response) -> str:
    """오류 응답에서 원인을 알 수 있는 부분 (rsp_cd·rsp_msg, 아니면 본문 앞부분)."""
    try:
        body = response.json()
        if isinstance(body, dict) and (body.get("rsp_cd") or body.get("rsp_msg")):
            return f"{body.get('rsp_cd', '')} {body.get('rsp_msg', '')}".strip()
    except ValueError:
        pass
    return response.text[:BODY_SUMMARY_LIMIT].replace("\n", " ").strip()


@dataclass
class LsResponse:
    tr_cd: str
    body: dict[str, Any]
    tr_cont: str = "N"
    tr_cont_key: str = ""

    @property
    def has_next(self) -> bool:
        return self.tr_cont == "Y" and bool(self.tr_cont_key)


class LsClient:
    def __init__(
        self,
        redis_client: redis.Redis,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not (settings.ls_app_key and settings.ls_app_secret and settings.ls_base_url):
            raise LsConfigError("LS_APP_KEY, LS_APP_SECRET, LS_BASE_URL을 .env에 넣으세요")
        self._redis = redis_client
        self._app_key = settings.ls_app_key.get_secret_value()
        self._app_secret = settings.ls_app_secret.get_secret_value()
        self._http = http or httpx.Client(base_url=settings.ls_base_url, timeout=httpx.Timeout(15.0, connect=5.0))
        self._buckets = {tr: TokenBucket(redis_client, f"{SOURCE}:{tr}", spec.rate) for tr, spec in ALLOWED_TRS.items()}
        self._sleep = sleep
        self._delete_if_equal = redis_client.register_script(_DELETE_IF_EQUAL_LUA)

    # ── 토큰 ─────────────────────────────────────────────

    def access_token(self, *, force_refresh: bool = False) -> str:
        if not force_refresh:
            cached = self._redis.get(TOKEN_KEY)
            if cached:
                return cached if isinstance(cached, str) else cached.decode()
        return self._issue_token(force_refresh)

    def _issue_token(self, force_refresh: bool) -> str:
        # 다른 워커가 발급 중이면 잠깐 기다렸다가 그 결과를 쓴다
        deadline = time.monotonic() + 30
        while not self._redis.set(TOKEN_LOCK_KEY, "1", nx=True, ex=30):
            if time.monotonic() > deadline:
                raise TimeoutError("LS 토큰 발급 잠금 대기 시간 초과")
            time.sleep(0.2)
            cached = self._redis.get(TOKEN_KEY)
            if cached and not force_refresh:
                return cached if isinstance(cached, str) else cached.decode()
        try:
            response = self._http.post(
                TOKEN_PATH,
                headers={"content-type": "application/x-www-form-urlencoded"},
                data={
                    "grant_type": "client_credentials",
                    "appkey": self._app_key,
                    "appsecretkey": self._app_secret,
                    "scope": "oob",
                },
            )
            response.raise_for_status()
            payload = response.json()
            token = payload.get("access_token")
            if not token:
                raise LsApiError("oauth2/token", payload.get("rsp_cd"), payload.get("rsp_msg") or "access_token 없음")
            expires_in = int(payload.get("expires_in") or 3600)
            ttl = max(60, expires_in - TOKEN_REFRESH_MARGIN_SEC)
            self._redis.set(TOKEN_KEY, token, ex=ttl)
            log.info("LS 토큰 발급 (유효 %ds, 캐시 %ds)", expires_in, ttl)
            return token
        finally:
            self._redis.delete(TOKEN_LOCK_KEY)

    def _drop_token(self, used: str, reason: str) -> None:
        """내가 쓴 토큰이 아직 공용 토큰이면 지운다. 다음 호출이 새로 받는다 (이미 다른 워커가 바꿨으면 그대로)."""
        dropped = bool(self._delete_if_equal(keys=[TOKEN_KEY], args=[used]))
        log.warning("LS %s, 토큰을 새로 받아 다시 보냄 (공용 토큰 %s)", reason, "지움" if dropped else "이미 바뀜",
                    extra={"event": "ls_token_refresh", "kind": reason})

    # ── TR 호출 ──────────────────────────────────────────

    def call(self, tr_cd: str, in_block: dict[str, Any], *, tr_cont: str = "N", tr_cont_key: str = "") -> LsResponse:
        """TR 한 번 호출. in_block은 {"<tr_cd>InBlock": {...}} 형태의 요청 본문.

        일시 오류는 기다렸다가 다시 보낸다. 401과 처음 만난 500은 토큰을 한 번 새로 받아 다시 보낸다
        (단, 본문이 호출 한도 초과(IGW00201 등)인 500은 토큰과 상관없어 기다렸다 다시 보낸다, #166)
        (재시도 횟수에 넣지 않음). LS는 무효가 된 토큰에 401 대신 500을 주기도 한다 (#126: 12/25 07시부터 전부 500,
        새 토큰으로는 정상). 새 토큰으로도 500이면 진짜 서버 오류로 보고 기다렸다 다시 보낸다.
        """
        spec = ALLOWED_TRS.get(tr_cd)
        if spec is None:
            raise ForbiddenEndpointError(f"LS: 허용 목록에 없는 TR {tr_cd}")

        attempt = 0
        token_refreshed = False
        while True:
            attempt += 1
            try:
                return self._send(spec, in_block, tr_cont, tr_cont_key)
            except _TokenExpired as e:
                if token_refreshed:
                    raise LsApiError(tr_cd, "401", "토큰을 새로 받아도 401") from None
                self._drop_token(e.token, f"{tr_cd} 401")
                token_refreshed = True
                attempt -= 1
            except LsRetryableError as e:
                if isinstance(e, _Http500) and not token_refreshed:
                    self._drop_token(e.token, f"{tr_cd} 500 ({e})")
                    token_refreshed = True
                    attempt -= 1
                    continue
                if attempt >= RETRY_MAX_ATTEMPTS:
                    log.error("LS %s 재시도 %d번 모두 실패: %s", tr_cd, attempt, e,
                              extra={"event": "ls_retry_exhausted", "tr_cd": tr_cd})
                    raise
                delay = min(RETRY_MAX_SEC, RETRY_BASE_SEC * 2 ** (attempt - 1)) * random.uniform(0.5, 1.0)
                log.warning("LS %s 일시 오류, %.1f초 뒤 재시도 (%d/%d): %s",
                            tr_cd, delay, attempt, RETRY_MAX_ATTEMPTS, e, extra={
                                "event": "ls_retry", "tr_cd": tr_cd, "retry_attempt": attempt,
                                "delay_sec": round(delay, 2)})
                self._sleep(delay)

    def _send(self, spec: TrSpec, in_block: dict[str, Any], tr_cont: str, tr_cont_key: str) -> LsResponse:
        tr_cd = spec.tr_cd
        self._buckets[tr_cd].acquire()
        token = self.access_token()
        try:
            response = self._http.post(
                spec.path,
                headers={
                    "content-type": "application/json; charset=utf-8",
                    "authorization": f"Bearer {token}",
                    "tr_cd": tr_cd,
                    "tr_cont": tr_cont,
                    "tr_cont_key": tr_cont_key,
                    "mac_address": "",
                },
                json=in_block,
            )
        except httpx.TransportError as e:  # 타임아웃, 연결 끊김 등
            raise LsRetryableError(f"{type(e).__name__}: {e}") from e

        if response.status_code == 401:
            raise _TokenExpired(token)
        if response.status_code == 500:
            limited = _rate_limited_body(response)
            if limited:   # 한도 초과는 토큰 문제가 아니다: 토큰을 다시 받지 않고 기다렸다 다시 보낸다 (#166)
                raise LsRetryableError(f"호출 한도 초과 응답 (HTTP 500) {limited}")
            raise _Http500(f"HTTP 500 {_body_summary(response)}".strip(), token)
        if response.status_code in RETRYABLE_STATUS:
            raise LsRetryableError(f"HTTP {response.status_code} {_body_summary(response)}".strip())
        if 300 <= response.status_code < 400:
            # 조회 API는 리다이렉트할 일이 없다. LS는 점검·과부하 때 안내 페이지로 돌려보낸다 (실측 302 → /503.html)
            raise LsRetryableError(f"HTTP {response.status_code} → {response.headers.get('location', '')}")
        response.raise_for_status()  # 그 밖의 4xx는 다시 보내도 같다

        try:
            body = response.json()
        except ValueError as e:
            raise LsRetryableError("응답 JSON을 읽을 수 없음") from e
        rsp_cd = body.get("rsp_cd")
        if rsp_cd != SUCCESS_CODE:
            rsp_msg = body.get("rsp_msg") or ""
            if RATE_LIMITED_MSG.search(rsp_msg):
                raise LsRetryableError(f"호출 한도 초과 응답 {rsp_cd} {rsp_msg}")
            raise LsApiError(tr_cd, rsp_cd, rsp_msg)
        return LsResponse(
            tr_cd=tr_cd,
            body=body,
            tr_cont=response.headers.get("tr_cont", "N"),
            tr_cont_key=response.headers.get("tr_cont_key", ""),
        )

    def paginate(
        self,
        tr_cd: str,
        in_block: dict[str, Any],
        *,
        next_in_block: Callable[[dict[str, Any], LsResponse], dict[str, Any]] | None = None,
        max_pages: int = 100,
    ) -> Iterator[LsResponse]:
        """연속 조회. 헤더 tr_cont=Y인 동안 다음 페이지를 받는다.

        next_in_block: 다음 요청 본문을 만드는 함수 (예: t8410은 응답 OutBlock의 cts_date를 InBlock에 넣는다).
                       없으면 같은 본문을 tr_cont_key와 함께 다시 보낸다.
        """
        block, cont, key = in_block, "N", ""
        for page in range(1, max_pages + 1):
            response = self.call(tr_cd, block, tr_cont=cont, tr_cont_key=key)
            yield response
            if not response.has_next:
                return
            block = next_in_block(block, response) if next_in_block else block
            cont, key = "Y", response.tr_cont_key
        raise LsApiError(tr_cd, None, f"연속 조회가 {max_pages}페이지를 넘음 (조건 확인 필요)")

    def close(self) -> None:
        self._http.close()
