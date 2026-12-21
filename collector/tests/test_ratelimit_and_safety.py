import logging

import httpx
import pytest

from finminer_collector.log import SecretMaskingFilter
from finminer_collector.ratelimit import RateLimit, TokenBucket
from finminer_collector.sources.base import ForbiddenEndpointError, SourceAdapter


def test_token_bucket_limits_burst_and_shares_state(redis_client):
    limit = RateLimit(capacity=3, refill_per_sec=1.0)
    a = TokenBucket(redis_client, "DART", limit)
    b = TokenBucket(redis_client, "DART", limit)  # 다른 워커라도 같은 출처면 한도를 함께 쓴다
    results = [a.try_acquire()[0], b.try_acquire()[0], a.try_acquire()[0], b.try_acquire()[0]]
    assert results == [True, True, True, False]
    allowed, wait_ms = a.try_acquire()
    assert not allowed and 0 < wait_ms <= 1000


class FakeSource(SourceAdapter):
    SOURCE = "DART"
    BASE_URL = "https://example.invalid"
    RATE_LIMIT = RateLimit(capacity=10, refill_per_sec=10)
    ALLOWED_PATHS = frozenset({"/api/list.json"})


def test_adapter_blocks_paths_outside_allowlist(redis_client):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    adapter = FakeSource(redis_client, http=httpx.Client(base_url=FakeSource.BASE_URL, transport=transport))
    assert adapter.get("/api/list.json").json() == {"ok": True}
    with pytest.raises(ForbiddenEndpointError):
        adapter.post("/uapi/domestic-stock/v1/trading/order-cash", json={})


def test_unknown_source_value_is_rejected(redis_client):
    class BadSource(FakeSource):
        SOURCE = "KRX"  # DB CHECK 제약에 없는 값

    with pytest.raises(ValueError):
        BadSource(redis_client, http=httpx.Client())


def test_secrets_are_masked_in_logs():
    f = SecretMaskingFilter(["super-secret-value"])
    record = logging.LogRecord("x", logging.INFO, __file__, 1,
                               "pw=super-secret-value Authorization: Bearer abc.def appkey=XYZ123&crtfc_key=9999",
                               None, None)
    f.filter(record)
    message = record.getMessage()
    for leaked in ["super-secret-value", "abc.def", "XYZ123", "9999"]:
        assert leaked not in message


def test_settings_require_credentials_from_env(monkeypatch):
    """접속 정보는 기본값 없이 .env(환경 변수)에서만 온다. 없으면 바로 실패한다."""
    import pydantic

    from finminer_collector.config import Settings

    keys = ["POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD",
            "REDIS_HOST", "REDIS_PORT", "REDIS_PASSWORD"]
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(pydantic.ValidationError) as excinfo:
        Settings(_env_file=None)
    missing = {e["loc"][0] for e in excinfo.value.errors()}
    assert missing == {k.lower() for k in keys}
