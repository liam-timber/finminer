"""LS증권 Open API 어댑터.

- 토큰: /oauth2/token으로 발급해 Redis(token:ls)에 만료 전까지 두고 모든 워커가 함께 쓴다.
  동시에 여러 워커가 발급하지 않도록 잠금을 건다. 401이면 한 번 새로 발급해 다시 호출한다.
- 허용 TR: (경로, tr_cd) 쌍으로 등록한 조회 TR만 호출한다. 주문·정정·취소 경로는 요청 자체를 막는다 (#39).
- 호출 제한: TR마다 한도가 달라 rate:LS:<tr_cd>로 따로 센다. 한도 값은 LS 공지로 확인해서 넣는다 (확인 필요).
- 연속 조회: 응답 헤더 tr_cont=Y면 tr_cont_key로 다음 페이지를 받는다.
- 응답 rsp_cd가 00000이 아니면 LsApiError. 워커의 재시도 대상이 된다.

토큰 발급 요청 형식(grant_type, appkey, appsecretkey, scope=oob)은 LS 문서 기준으로 맞췄다 (실호출로 확인 필요).
"""

from __future__ import annotations

import logging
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


@dataclass(frozen=True)
class TrSpec:
    tr_cd: str
    path: str
    rate: RateLimit


# 조회 전용으로 확인한 TR만. 새 TR을 넣을 때는 주문·정정·취소 계열이 아닌지 명세로 확인한다
ALLOWED_TRS: dict[str, TrSpec] = {
    # 한도는 확인 전이라 보수적으로 초당 1회
    "t9945": TrSpec("t9945", "/stock/market-data", RateLimit(capacity=1, refill_per_sec=1.0)),  # 종목 마스터
    "t8410": TrSpec("t8410", "/stock/chart", RateLimit(capacity=1, refill_per_sec=1.0)),        # 일·주·월봉
    "t1717": TrSpec("t1717", "/stock/frgr-itt", RateLimit(capacity=1, refill_per_sec=1.0)),     # 투자자별 매매
}


class LsApiError(RuntimeError):
    def __init__(self, tr_cd: str, rsp_cd: str | None, rsp_msg: str | None) -> None:
        super().__init__(f"{tr_cd}: {rsp_cd} {rsp_msg}")
        self.tr_cd = tr_cd
        self.rsp_cd = rsp_cd
        self.rsp_msg = rsp_msg


class LsConfigError(RuntimeError):
    pass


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
    def __init__(self, redis_client: redis.Redis, settings: Settings, http: httpx.Client | None = None) -> None:
        if not (settings.ls_app_key and settings.ls_app_secret and settings.ls_base_url):
            raise LsConfigError("LS_APP_KEY, LS_APP_SECRET, LS_BASE_URL을 .env에 넣으세요")
        self._redis = redis_client
        self._app_key = settings.ls_app_key.get_secret_value()
        self._app_secret = settings.ls_app_secret.get_secret_value()
        self._http = http or httpx.Client(base_url=settings.ls_base_url, timeout=httpx.Timeout(15.0, connect=5.0))
        self._buckets = {tr: TokenBucket(redis_client, f"{SOURCE}:{tr}", spec.rate) for tr, spec in ALLOWED_TRS.items()}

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

    # ── TR 호출 ──────────────────────────────────────────

    def call(self, tr_cd: str, in_block: dict[str, Any], *, tr_cont: str = "N", tr_cont_key: str = "") -> LsResponse:
        """TR 한 번 호출. in_block은 {"<tr_cd>InBlock": {...}} 형태의 요청 본문."""
        spec = ALLOWED_TRS.get(tr_cd)
        if spec is None:
            raise ForbiddenEndpointError(f"LS: 허용 목록에 없는 TR {tr_cd}")

        for attempt in (1, 2):
            self._buckets[tr_cd].acquire()
            response = self._http.post(
                spec.path,
                headers={
                    "content-type": "application/json; charset=utf-8",
                    "authorization": f"Bearer {self.access_token(force_refresh=attempt == 2)}",
                    "tr_cd": tr_cd,
                    "tr_cont": tr_cont,
                    "tr_cont_key": tr_cont_key,
                    "mac_address": "",
                },
                json=in_block,
            )
            if response.status_code == 401 and attempt == 1:
                log.warning("LS 401, 토큰 재발급 후 재시도: %s", tr_cd)
                self._redis.delete(TOKEN_KEY)
                continue
            response.raise_for_status()
            break

        body = response.json()
        rsp_cd = body.get("rsp_cd")
        if rsp_cd != SUCCESS_CODE:
            raise LsApiError(tr_cd, rsp_cd, body.get("rsp_msg"))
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
