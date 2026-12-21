"""출처별 호출 제한 (토큰 버킷).

여러 워커가 같은 출처를 호출해도 한도를 함께 지키도록 Redis에 상태를 두고 Lua로 원자적으로 계산한다.
키: rate:{source}. 버킷은 capacity개까지 쌓이고 초당 refill_per_sec개씩 채워진다.
출처별 실제 한도는 약관·문서로 확인해서 넣는다 (확인 필요 값은 보수적으로).
"""

import time
from dataclasses import dataclass

import redis

# KEYS[1]=버킷 키, ARGV: capacity, refill_per_sec, now_ms, cost
# 반환: {허용 여부(1/0), 기다려야 할 ms}
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])

local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil then
  tokens = capacity
  ts = now
end

local elapsed = math.max(0, now - ts) / 1000.0
tokens = math.min(capacity, tokens + elapsed * rate)

local allowed = 0
local wait_ms = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  wait_ms = math.ceil((cost - tokens) / rate * 1000)
end

redis.call('HSET', key, 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', key, math.ceil(capacity / rate * 1000) + 60000)
return {allowed, wait_ms}
"""


@dataclass(frozen=True)
class RateLimit:
    capacity: int
    refill_per_sec: float


class TokenBucket:
    def __init__(self, client: redis.Redis, source: str, limit: RateLimit) -> None:
        self._client = client
        self._key = f"rate:{source}"
        self._limit = limit
        self._script = client.register_script(_TOKEN_BUCKET_LUA)

    def try_acquire(self, cost: int = 1) -> tuple[bool, int]:
        allowed, wait_ms = self._script(
            keys=[self._key],
            args=[self._limit.capacity, self._limit.refill_per_sec, int(time.time() * 1000), cost],
        )
        return bool(allowed), int(wait_ms)

    def acquire(self, cost: int = 1, *, timeout_sec: float = 60.0) -> None:
        """토큰이 생길 때까지 기다린다. timeout을 넘기면 예외."""
        deadline = time.monotonic() + timeout_sec
        while True:
            allowed, wait_ms = self.try_acquire(cost)
            if allowed:
                return
            if time.monotonic() + wait_ms / 1000 > deadline:
                raise TimeoutError(f"{self._key}: 호출 한도 대기 시간 초과")
            time.sleep(wait_ms / 1000)
