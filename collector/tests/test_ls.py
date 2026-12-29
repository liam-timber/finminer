"""LS 어댑터 단위 테스트. 가짜 LS 서버(httpx.MockTransport)와 실제 Redis 컨테이너를 쓴다."""

import json

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector.config import Settings
from finminer_collector.sources.base import ForbiddenEndpointError
from finminer_collector.sources.ls import TOKEN_KEY, LsApiError, LsClient, LsConfigError


class FakeLs:
    """요청을 기록하고 정해 둔 응답을 돌려주는 가짜 LS 서버."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.tokens_issued = 0
        self.reject_token: str | None = None
        self.reject_with_500: str | None = None   # 이 토큰이면 401 대신 500 (#126: 무효 토큰에 LS가 500을 줌)
        self.always_500 = False                    # 토큰과 상관없이 500 (진짜 서버 오류)
        self.pages: list[tuple[dict, dict]] = []  # (응답 헤더, 응답 본문)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/oauth2/token":
            self.tokens_issued += 1
            return httpx.Response(200, json={"access_token": f"tok-{self.tokens_issued}", "expires_in": 86400})
        if request.headers["authorization"] == f"Bearer {self.reject_token}":
            return httpx.Response(401, json={"rsp_msg": "token expired"})
        if self.always_500 or request.headers["authorization"] == f"Bearer {self.reject_with_500}":
            return httpx.Response(500, json={"rsp_cd": "IGW99999", "rsp_msg": "서버 오류"})
        headers, body = self.pages.pop(0) if self.pages else ({}, {"rsp_cd": "00000"})
        return httpx.Response(200, headers=headers, json=body)


@pytest.fixture()
def ls_settings(settings) -> Settings:
    return settings.model_copy(update={
        "ls_app_key": SecretStr("app-key-123456"), "ls_app_secret": SecretStr("app-secret-abcdef"),
        "ls_base_url": "https://ls.invalid",
    })


@pytest.fixture()
def fake_ls():
    return FakeLs()


def _client(redis_client, ls_settings, fake_ls) -> LsClient:
    http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake_ls.handler))
    return LsClient(redis_client, ls_settings, http=http)


def test_token_is_cached_in_redis_and_shared(redis_client, ls_settings, fake_ls):
    a = _client(redis_client, ls_settings, fake_ls)
    b = _client(redis_client, ls_settings, fake_ls)  # 다른 워커
    assert a.access_token() == "tok-1"
    assert b.access_token() == "tok-1"
    assert fake_ls.tokens_issued == 1
    assert 0 < redis_client.ttl(TOKEN_KEY) <= 86400 - 300


def test_token_request_sends_credentials_as_form(redis_client, ls_settings, fake_ls):
    _client(redis_client, ls_settings, fake_ls).access_token()
    request = fake_ls.requests[0]
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    body = request.content.decode()
    assert "grant_type=client_credentials" in body and "appkey=app-key-123456" in body and "scope=oob" in body


def test_call_sends_tr_headers_and_parses_body(redis_client, ls_settings, fake_ls):
    fake_ls.pages = [({}, {"rsp_cd": "00000", "t9945OutBlock": [{"shcode": "000020"}]})]
    response = _client(redis_client, ls_settings, fake_ls).call("t9945", {"t9945InBlock": {"gubun": "1"}})
    request = fake_ls.requests[-1]
    assert request.url.path == "/stock/market-data"
    assert request.headers["tr_cd"] == "t9945" and request.headers["authorization"] == "Bearer tok-1"
    assert json.loads(request.content) == {"t9945InBlock": {"gubun": "1"}}
    assert response.body["t9945OutBlock"][0]["shcode"] == "000020"


def test_401_refreshes_token_once(redis_client, ls_settings, fake_ls):
    client = _client(redis_client, ls_settings, fake_ls)
    client.access_token()          # tok-1 캐시
    fake_ls.reject_token = "tok-1"  # 서버에서 만료됨
    client.call("t9945", {"t9945InBlock": {"gubun": "1"}})
    assert fake_ls.tokens_issued == 2
    assert redis_client.get(TOKEN_KEY) == "tok-2"


def test_error_rsp_cd_raises(redis_client, ls_settings, fake_ls):
    fake_ls.pages = [({}, {"rsp_cd": "IGW00121", "rsp_msg": "유효하지 않은 요청"})]
    with pytest.raises(LsApiError) as excinfo:
        _client(redis_client, ls_settings, fake_ls).call("t1717", {"t1717InBlock": {}})
    assert excinfo.value.rsp_cd == "IGW00121"


def test_order_tr_is_blocked_before_any_request(redis_client, ls_settings, fake_ls):
    client = _client(redis_client, ls_settings, fake_ls)
    with pytest.raises(ForbiddenEndpointError):
        client.call("CSPAT00601", {"CSPAT00601InBlock1": {}})  # 현물 주문 TR
    assert fake_ls.requests == []


def test_paginate_follows_tr_cont_and_next_block(redis_client, ls_settings, fake_ls):
    fake_ls.pages = [
        ({"tr_cont": "Y", "tr_cont_key": "k1"}, {"rsp_cd": "00000", "t8410OutBlock": {"cts_date": "20230101"}}),
        ({"tr_cont": "N", "tr_cont_key": ""}, {"rsp_cd": "00000", "t8410OutBlock": {"cts_date": ""}}),
    ]
    client = _client(redis_client, ls_settings, fake_ls)
    client._buckets["t8410"]._limit = type(client._buckets["t8410"]._limit)(capacity=10, refill_per_sec=10)

    def next_block(block, response):
        return {"t8410InBlock": {**block["t8410InBlock"], "cts_date": response.body["t8410OutBlock"]["cts_date"]}}

    pages = list(client.paginate("t8410", {"t8410InBlock": {"shcode": "078020", "cts_date": ""}}, next_in_block=next_block))
    assert len(pages) == 2
    second = fake_ls.requests[-1]
    assert second.headers["tr_cont"] == "Y" and second.headers["tr_cont_key"] == "k1"
    assert json.loads(second.content)["t8410InBlock"]["cts_date"] == "20230101"


def test_missing_ls_settings_fail_fast(redis_client, settings):
    with pytest.raises(LsConfigError):
        LsClient(redis_client, settings)


# ── 일시 오류 재시도 ────────────────────────────────────

class FlakyLs:
    """정해 둔 오류를 차례로 낸 뒤 성공하는 가짜 LS. 오류 항목: 상태 코드(int), 예외, 본문(dict), "badjson",
    (상태 코드, 본문) 튜플."""

    def __init__(self, failures) -> None:
        self.failures = list(failures)
        self.tr_requests = 0
        self.tokens_issued = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            self.tokens_issued += 1
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        self.tr_requests += 1
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            if isinstance(failure, int):
                return httpx.Response(failure, json={})
            if isinstance(failure, tuple):
                return httpx.Response(failure[0], json=failure[1])
            if failure == "badjson":
                return httpx.Response(200, content=b"<html>gateway</html>")
            return httpx.Response(200, json=failure)
        return httpx.Response(200, json={"rsp_cd": "00000", "t1717OutBlock": []})


def _flaky_client(redis_client, ls_settings, flaky, sleeps):
    from finminer_collector.ratelimit import RateLimit
    http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(flaky.handler))
    client = LsClient(redis_client, ls_settings, http=http, sleep=sleeps.append)
    client._buckets["t1717"]._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    return client


def test_transient_errors_are_retried_with_backoff(redis_client, ls_settings):
    flaky = FlakyLs([
        httpx.ReadTimeout("timeout"),
        httpx.ConnectError("reset"),
        503,
        "badjson",
    ])
    sleeps: list[float] = []
    response = _flaky_client(redis_client, ls_settings, flaky, sleeps).call("t1717", {"t1717InBlock": {}})
    assert response.body["rsp_cd"] == "00000"
    assert flaky.tr_requests == 5
    # 2, 4, 8, 16초 × 지터(50~100%)
    assert len(sleeps) == 4
    for slept, base in zip(sleeps, [2, 4, 8, 16]):
        assert base * 0.5 <= slept <= base


def test_rate_limited_response_is_retried(redis_client, ls_settings):
    flaky = FlakyLs([429, {"rsp_cd": "IGW00201", "rsp_msg": "초당 전송건수를 초과하였습니다."}])
    sleeps: list[float] = []
    _flaky_client(redis_client, ls_settings, flaky, sleeps).call("t1717", {"t1717InBlock": {}})
    assert flaky.tr_requests == 3 and len(sleeps) == 2


def test_rate_limited_500_does_not_refresh_token(redis_client, ls_settings):
    """#166 실측: HTTP 500 + IGW00201 "호출 거래건수를 초과하였습니다." → 토큰을 다시 받지 않고 기다렸다 다시."""
    limited = (500, {"rsp_cd": "IGW00201", "rsp_msg": "호출 거래건수를 초과하였습니다."})
    flaky = FlakyLs([limited, limited, (500, {"rsp_cd": "IGW00999", "rsp_msg": "거래건수 초과"})])
    sleeps: list[float] = []
    response = _flaky_client(redis_client, ls_settings, flaky, sleeps).call("t1717", {"t1717InBlock": {}})
    assert response.body["rsp_cd"] == "00000"
    assert flaky.tokens_issued == 1                  # 처음 한 번만 (재발급 없음)
    assert flaky.tr_requests == 4 and len(sleeps) == 3


def test_gives_up_after_max_attempts(redis_client, ls_settings):
    from finminer_collector.sources.ls import RETRY_MAX_ATTEMPTS, LsRetryableError
    flaky = FlakyLs([502] * 10)
    sleeps: list[float] = []
    with pytest.raises(LsRetryableError):
        _flaky_client(redis_client, ls_settings, flaky, sleeps).call("t1717", {"t1717InBlock": {}})
    assert flaky.tr_requests == RETRY_MAX_ATTEMPTS
    assert len(sleeps) == RETRY_MAX_ATTEMPTS - 1


def test_bad_request_is_not_retried(redis_client, ls_settings):
    flaky = FlakyLs([{"rsp_cd": "IGW00121", "rsp_msg": "유효하지 않은 요청"}])
    sleeps: list[float] = []
    with pytest.raises(LsApiError):
        _flaky_client(redis_client, ls_settings, flaky, sleeps).call("t1717", {"t1717InBlock": {}})
    assert flaky.tr_requests == 1 and sleeps == []


def test_other_4xx_is_not_retried(redis_client, ls_settings):
    flaky = FlakyLs([400])
    sleeps: list[float] = []
    with pytest.raises(httpx.HTTPStatusError):
        _flaky_client(redis_client, ls_settings, flaky, sleeps).call("t1717", {"t1717InBlock": {}})
    assert flaky.tr_requests == 1 and sleeps == []


def test_maintenance_redirect_is_retried(redis_client, ls_settings):
    """실측: LS가 점검·과부하 때 302 → /503.html을 준다 (003240·005750 t1717). 일시 오류로 다시 보낸다 (#95)."""
    class Redirecting(FlakyLs):
        def handler(self, request):
            if request.url.path != "/oauth2/token" and self.failures:
                self.tr_requests += 1
                self.failures.pop(0)
                return httpx.Response(302, headers={"location": "/503.html"})
            return super().handler(request)

    flaky = Redirecting([302, 302])
    sleeps: list[float] = []
    response = _flaky_client(redis_client, ls_settings, flaky, sleeps).call("t1717", {"t1717InBlock": {}})
    assert response.body["rsp_cd"] == "00000"
    assert flaky.tr_requests == 3 and len(sleeps) == 2


# ── 무효 토큰에 500 (#126) ──────────────────────────────

def test_500_with_stale_token_refreshes_once_and_succeeds(redis_client, ls_settings, fake_ls):
    sleeps = []
    http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake_ls.handler))
    client = LsClient(redis_client, ls_settings, http=http, sleep=sleeps.append)
    client.access_token()                 # tok-1 캐시
    fake_ls.reject_with_500 = "tok-1"     # LS에서 무효가 됐는데 401이 아니라 500
    response = client.call("t9945", {"t9945InBlock": {"gubun": "1"}})
    assert response.body["rsp_cd"] == "00000"
    assert fake_ls.tokens_issued == 2 and redis_client.get(TOKEN_KEY) == "tok-2"
    assert sleeps == []                   # 기다리지 않고 바로 새 토큰으로


def test_500_with_fresh_token_is_retried_then_fails(redis_client, ls_settings, fake_ls):
    from finminer_collector.sources.ls import RETRY_MAX_ATTEMPTS, LsRetryableError
    sleeps = []
    http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake_ls.handler))
    client = LsClient(redis_client, ls_settings, http=http, sleep=sleeps.append)
    fake_ls.always_500 = True
    with pytest.raises(LsRetryableError, match="IGW99999 서버 오류"):    # 응답 본문이 오류에 남는다
        client.call("t9945", {"t9945InBlock": {"gubun": "1"}})
    assert fake_ls.tokens_issued == 2                 # 토큰은 한 번만 새로 받는다
    assert len(sleeps) == RETRY_MAX_ATTEMPTS - 1      # 그다음은 일반 재시도


def test_token_is_dropped_only_if_still_the_one_used(redis_client, ls_settings, fake_ls):
    client = _client(redis_client, ls_settings, fake_ls)
    redis_client.set(TOKEN_KEY, "tok-new")            # 다른 워커가 이미 새로 받음
    client._drop_token("tok-old", "test")
    assert redis_client.get(TOKEN_KEY) == "tok-new"   # 남의 새 토큰은 지우지 않는다
    client._drop_token("tok-new", "test")
    assert redis_client.get(TOKEN_KEY) is None
