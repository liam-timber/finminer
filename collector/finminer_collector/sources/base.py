"""출처 어댑터 공통 기반.

- 출처마다 SOURCE(행의 source 값), 호출 한도, **허용된 조회 경로 목록**을 정한다.
- 허용 목록에 없는 경로는 요청 자체를 막는다. 증권사 주문 API 같은 쓰기 경로가 실수로라도 호출되지 않게 한다 (#39).
- 같은 출처로만 재시도한다. 다른 출처로 자동 전환하지 않는다.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar

import httpx
import redis

from ..ratelimit import RateLimit, TokenBucket

log = logging.getLogger(__name__)

# DB CHECK 제약(chk_*_source)과 같은 값만 쓴다
SOURCES = {"DATA_GO_KR", "LS", "DART", "NAVER", "CALC"}


class ForbiddenEndpointError(RuntimeError):
    pass


class SourceAdapter:
    SOURCE: ClassVar[str]
    BASE_URL: ClassVar[str]
    RATE_LIMIT: ClassVar[RateLimit]
    # 조회 전용으로 확인한 경로만 넣는다. 주문·정정·취소 등 쓰기 API는 절대 넣지 않는다
    ALLOWED_PATHS: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, redis_client: redis.Redis, http: httpx.Client | None = None) -> None:
        if self.SOURCE not in SOURCES:
            raise ValueError(f"알 수 없는 source: {self.SOURCE}")
        self._bucket = TokenBucket(redis_client, self.SOURCE, self.RATE_LIMIT)
        self._http = http or httpx.Client(base_url=self.BASE_URL, timeout=httpx.Timeout(10.0, connect=5.0))

    def get(self, path: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> httpx.Response:
        self._check_allowed(path)
        self._bucket.acquire()
        response = self._http.get(path, params=params, headers=headers)
        response.raise_for_status()
        return response

    def post(self, path: str, *, json: Any = None, headers: dict[str, str] | None = None) -> httpx.Response:
        """일부 증권사 조회 TR은 POST로 호출한다. 그래도 허용 목록에 있는 경로만."""
        self._check_allowed(path)
        self._bucket.acquire()
        response = self._http.post(path, json=json, headers=headers)
        response.raise_for_status()
        return response

    def _check_allowed(self, path: str) -> None:
        if path not in self.ALLOWED_PATHS:
            raise ForbiddenEndpointError(f"{self.SOURCE}: 허용 목록에 없는 경로 {path}")

    def close(self) -> None:
        self._http.close()
