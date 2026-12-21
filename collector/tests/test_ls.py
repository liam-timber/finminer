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
        self.pages: list[tuple[dict, dict]] = []  # (응답 헤더, 응답 본문)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/oauth2/token":
            self.tokens_issued += 1
            return httpx.Response(200, json={"access_token": f"tok-{self.tokens_issued}", "expires_in": 86400})
        if request.headers["authorization"] == f"Bearer {self.reject_token}":
            return httpx.Response(401, json={"rsp_msg": "token expired"})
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
