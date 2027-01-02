"""지수 일봉 (#26): t8429 → market_index, index_daily. 가짜 LS 서버 + 실제 PostgreSQL·Redis."""

import json
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import index_daily as ix
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.retry_failures import TARGET_PARAMS
from finminer_collector.runs import start_run
from finminer_collector.sources.ls import LsClient


def bar(d: date, close: str) -> dict:
    return {"date": d.strftime("%Y%m%d"), "open": close, "high": close, "low": close, "close": close,
            "jdiff_vol": 200860, "value": 13896603}


def weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class FakeT8429:
    """최근부터 qrycnt개씩. 다음 페이지는 OutBlock.cts_date(이번 페이지 가장 이른 날의 전날)를 InBlock.cts_date로."""

    def __init__(self, bars_by_code: dict[str, list[dict]], fail_codes=()) -> None:
        self.bars = {c: sorted(b, key=lambda x: x["date"]) for c, b in bars_by_code.items()}
        self.fail_codes = set(fail_codes)
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        assert request.url.path == "/indtp/chart"
        block = json.loads(request.content)["t8429InBlock"]
        self.requests.append(block)
        if block["shcode"] in self.fail_codes:
            return httpx.Response(200, json={"rsp_cd": "IGW00121", "rsp_msg": "오류"})
        limit = block["cts_date"].strip() or block["edate"]
        rows = [b for b in self.bars.get(block["shcode"], []) if b["date"] <= limit]
        page = rows[-block["qrycnt"]:]
        more = len(rows) > len(page)
        nxt = (date(int(page[0]["date"][:4]), int(page[0]["date"][4:6]), int(page[0]["date"][6:]))
               - timedelta(days=1)).strftime("%Y%m%d") if more else ""
        return httpx.Response(200, headers={"tr_cont": "Y" if more else "N", "tr_cont_key": "k" if more else ""},
                              json={"rsp_cd": "00000", "t8429OutBlock": {"shcode": block["shcode"], "cts_date": nxt},
                                    "t8429OutBlock1": page})


@pytest.fixture()
def ls_settings(settings):
    return settings.model_copy(update={
        "ls_app_key": SecretStr("k"), "ls_app_secret": SecretStr("s"), "ls_base_url": "https://ls.invalid"})


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE index_daily, market_index, collection_failure, collection_run RESTART IDENTITY CASCADE")


def use(monkeypatch, redis_client, ls_settings, fake, page_size=None):
    def factory(ctx):
        http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake.handler))
        client = LsClient(redis_client, ls_settings, http=http)
        client._buckets["t8429"]._limit = RateLimit(capacity=1000, refill_per_sec=1000)
        return client
    monkeypatch.setattr(ix, "client_factory", factory)
    if page_size:
        monkeypatch.setattr(ix, "PAGE_SIZE", page_size)


def run(conn, redis_client, ls_settings, params):
    job = Job(type=ix.JOB_TYPE, params=params)
    run_id = start_run(conn, job.type, None, job.params)
    conn.commit()
    return ix.handle(JobContext(conn, run_id, job, redis_client, ls_settings), params)


def test_parse_keeps_received_values():
    b = ix.parse_bars([bar(date(2026, 12, 30), "5177.80"), {"date": "20261231", "close": "0"}])
    assert len(b) == 1
    assert (b[0].trade_date, b[0].close_value, b[0].volume_k, b[0].trading_value_mil) == (
        date(2026, 12, 30), Decimal("5177.80"), 200860, 13896603)


def test_handler_pages_back_to_start_and_is_idempotent(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    days = weekdays(date(2026, 11, 2), 30)
    fake = FakeT8429({"001": [bar(d, f"{5000 + i}.50") for i, d in enumerate(days)],
                      "301": [bar(d, f"{700 + i}.25") for i, d in enumerate(days)]})
    use(monkeypatch, redis_client, ls_settings, fake, page_size=7)    # 여러 페이지를 이어 받는지
    assert HANDLERS[ix.JOB_TYPE] is ix.handle and TARGET_PARAMS[ix.JOB_TYPE] == "index_codes"
    params = {"from": days[5].isoformat(), "to": days[-1].isoformat()}
    with pool.connection() as conn:
        result = run(conn, redis_client, ls_settings, params)
        run(conn, redis_client, ls_settings, params)                      # 다시 받아도 그대로
        indexes = conn.execute("SELECT code, name, market, source FROM market_index ORDER BY code").fetchall()
        counts = conn.execute("""SELECT m.code, count(*), min(d.trade_date), max(d.trade_date), max(d.close_value)
                                 FROM index_daily d JOIN market_index m ON m.id = d.index_id GROUP BY 1 ORDER BY 1""").fetchall()
    assert (result.total_count, result.success_count) == (2, 2)
    assert indexes == [("001", "종합", "KOSPI", "LS"), ("301", "코스닥 종합", "KOSDAQ", "LS")]
    assert counts == [("001", 25, days[5], days[-1], Decimal("5029.50")),
                      ("301", 25, days[5], days[-1], Decimal("729.25"))]
    # 구간 시작보다 이른 페이지까지 가면 멈춘다 (30일 / 7개씩 → 전체 5페이지보다 적게)
    assert len([r for r in fake.requests if r["shcode"] == "001"]) <= 4 * 2


def test_failure_is_recorded_per_index(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    days = weekdays(date(2026, 12, 1), 5)
    fake = FakeT8429({"001": [bar(d, "5000") for d in days]}, fail_codes={"301"})
    use(monkeypatch, redis_client, ls_settings, fake)
    with pool.connection() as conn:
        result = run(conn, redis_client, ls_settings, {"from": days[0].isoformat(), "to": days[-1].isoformat()})
        failures = conn.execute("SELECT target_key, tr_id FROM collection_failure").fetchall()
        saved = conn.execute("SELECT count(*) FROM index_daily").fetchone()[0]
    assert (result.total_count, result.success_count) == (2, 1)
    assert failures == [("301", "t8429")] and saved == 5


def test_unknown_index_code_is_an_error(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    use(monkeypatch, redis_client, ls_settings, FakeT8429({}))
    with pool.connection() as conn, pytest.raises(ValueError):
        run(conn, redis_client, ls_settings, {"index_codes": ["999"], "from": "2026-12-01", "to": "2026-12-31"})
