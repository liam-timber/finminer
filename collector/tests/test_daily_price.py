"""원주가 일봉 (t8410) 파싱·연속 조회·저장·상장일·작업 핸들러·백필 넣기 테스트.

가짜 LS 서버(httpx.MockTransport) + 실제 PostgreSQL·Redis 컨테이너.
"""

import argparse
import json
import logging
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import daily_price
from finminer_collector.__main__ import _backfill
from finminer_collector.daily_price import LS_HISTORY_START, fetch_range, parse_rows, save
from finminer_collector.jobqueue import Job, JobContext, JobQueue
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.retry_failures import TARGET_PARAMS
from finminer_collector.runs import start_run
from finminer_collector.sources.ls import LsClient


def _started(conn, run_id):
    """워커처럼 실행 기록(RUNNING)을 먼저 커밋한다 (#133: 대상마다 커밋·실패 대상 롤백이 이 행을 지우지 않게)."""
    conn.commit()
    return run_id


def row(d: date, close=186200, open_=180500, high=187200, low=177300, vol=19890148, jongchk=0, rate="0.00"):
    return {"date": d.strftime("%Y%m%d"), "open": open_, "high": high, "low": low, "close": close,
            "jdiff_vol": vol, "value": 3630932, "jongchk": jongchk, "rate": rate, "pricechk": 0,
            "ratevalue": 0, "sign": "2"}


def weekdays(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1) if (start + timedelta(days=i)).weekday() < 5]


class FakeT8410:
    """실제처럼: 최근 구간부터 qrycnt개씩, 한 페이지 안은 날짜 오름차순, cts_date = 다음 페이지 기준(가장 오래된 날 전날)."""

    def __init__(self, first_day: date = date(1985, 1, 4), fail_codes=()) -> None:
        self.first_day = first_day
        self.fail_codes = set(fail_codes)
        self.requests: list[tuple[dict, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        block = json.loads(request.content)["t8410InBlock"]
        self.requests.append((block, request.headers["tr_cont"]))
        if block["shcode"] in self.fail_codes:
            return httpx.Response(200, json={"rsp_cd": "IGW00121", "rsp_msg": "오류"})
        sdate = date(int(block["sdate"][:4]), int(block["sdate"][4:6]), int(block["sdate"][6:]))
        edate = date(int(block["edate"][:4]), int(block["edate"][4:6]), int(block["edate"][6:]))
        if block["cts_date"]:
            edate = date(int(block["cts_date"][:4]), int(block["cts_date"][4:6]), int(block["cts_date"][6:]))
        days = [d for d in weekdays(max(sdate, self.first_day), edate)]
        page = days[-block["qrycnt"]:]
        more = len(days) > len(page)
        cts = (page[0] - timedelta(days=1)).strftime("%Y%m%d") if more else ""
        headers = {"tr_cont": "Y" if more else "N", "tr_cont_key": "0"}
        return httpx.Response(200, headers=headers, json={
            "rsp_cd": "00000", "t8410OutBlock": {"shcode": block["shcode"], "cts_date": cts},
            "t8410OutBlock1": [row(d) for d in page]})


@pytest.fixture()
def ls_settings(settings):
    return settings.model_copy(update={
        "ls_app_key": SecretStr("k"), "ls_app_secret": SecretStr("s"), "ls_base_url": "https://ls.invalid"})


def make_client(redis_client, ls_settings, fake) -> LsClient:
    http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake.handler))
    client = LsClient(redis_client, ls_settings, http=http)
    client._buckets["t8410"]._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    return client


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE daily_price, stock, company RESTART IDENTITY CASCADE")


def insert_stock(conn, code, *, listed=None, delisted=None) -> int:
    return conn.execute(
        """INSERT INTO stock (stock_code, isin, name, market, stock_type, listed_date, delisted_date, source)
           VALUES (%s, %s, '테스트', 'KOSPI', 'COMMON', %s, %s, 'LS') RETURNING id""",
        (code, f"KR7{code}003", listed, delisted)).fetchone()[0]


# ── 파싱·검사 ─────────────────────────────────────────

def test_parse_keeps_raw_values_and_skips_rows_without_close():
    bars = parse_rows([row(date(2026, 12, 21), jongchk=3, rate="25.00"),
                       row(date(2026, 12, 22), close=0),
                       row(date(2026, 12, 23), open_=0, high=0, low=0, vol=0)])  # 거래 없는 날
    assert [b.trade_date for b in bars] == [date(2026, 12, 21), date(2026, 12, 23)]
    first, no_trade = bars
    assert (first.close_price, first.volume, first.trading_value_mil) == (186200, 19890148, 3630932)
    assert (first.ls_jongchk, first.ls_rate) == (3, Decimal("25.00"))
    assert (no_trade.open_price, no_trade.high_price, no_trade.low_price) == (None, None, None)
    assert first.anomaly() is None and no_trade.anomaly() is None


def test_ohlc_anomaly_is_summarized_once(caplog):
    bars = parse_rows([row(date(2004, 1, d), low=190000) for d in (5, 6, 7)] + [row(date(2004, 1, 8))])
    with caplog.at_level(logging.WARNING, logger="finminer_collector.daily_price"):
        assert daily_price.log_anomalies("000050", bars) == 3
    records = [r for r in caplog.records if getattr(r, "event", None) == "price_anomaly"]
    assert len(records) == 1 and records[0].count == 3


# ── 연속 조회 ─────────────────────────────────────────

def test_fetch_range_follows_cts_date(redis_client, ls_settings, monkeypatch):
    monkeypatch.setattr(daily_price, "PAGE_SIZE", 10)
    fake = FakeT8410()
    bars = fetch_range(make_client(redis_client, ls_settings, fake), "005930", date(2026, 11, 2), date(2026, 12, 18))
    assert [b.trade_date for b in bars] == weekdays(date(2026, 11, 2), date(2026, 12, 18))
    assert len(fake.requests) == 4                                   # 34거래일 / 10
    first, second = fake.requests[0], fake.requests[1]
    assert first[0]["cts_date"] == "" and first[1] == "N"
    assert second[0]["cts_date"] != "" and second[1] == "Y"          # 이전 응답의 cts_date + tr_cont=Y
    assert all(b["sujung"] == "N" and b["gubun"] == "2" for b, _ in fake.requests)


# ── 저장·상장일 ───────────────────────────────────────

def test_save_is_idempotent_and_fills_listed_date_from_first_trade(pool, clean_tables):
    bars = parse_rows([row(d) for d in weekdays(date(2026, 1, 30), date(2026, 2, 5))])
    with pool.connection() as conn:
        stock_id = insert_stock(conn, "0001A0")
        save(conn, "0001A0", bars, full_history=True)
        save(conn, "0001A0", bars, full_history=True)
        count = conn.execute("SELECT count(*) FROM daily_price WHERE stock_id = %s", (stock_id,)).fetchone()[0]
        listed, = conn.execute("SELECT listed_date FROM stock WHERE id = %s", (stock_id,)).fetchone()
        source, value = conn.execute(
            "SELECT DISTINCT source, trading_value_mil FROM daily_price WHERE stock_id = %s", (stock_id,)).fetchone()
    assert count == 5 and listed == date(2026, 1, 30) and (source, value) == ("LS", 3630932)


@pytest.mark.parametrize(("first_day", "full_history", "existing", "expected"), [
    (LS_HISTORY_START, True, None, None),                  # 1985-01-04부터 있던 종목: 실제 상장일 모름
    (date(2026, 1, 30), False, None, None),                # 기간 일부만 받으면 첫날이 상장일이 아님
    (date(2026, 1, 30), True, date(2026, 1, 29), date(2026, 1, 29)),  # 이미 있으면 덮어쓰지 않음
])
def test_listed_date_is_only_filled_when_certain(pool, clean_tables, first_day, full_history, existing, expected):
    with pool.connection() as conn:
        stock_id = insert_stock(conn, "005930", listed=existing)
        save(conn, "005930", parse_rows([row(first_day), row(first_day + timedelta(days=3))]), full_history=full_history)
        assert conn.execute("SELECT listed_date FROM stock WHERE id = %s", (stock_id,)).fetchone()[0] == expected


# ── 작업 핸들러 ────────────────────────────────────────

def test_handler_collects_and_records_failures(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    fake = FakeT8410(first_day=date(2026, 1, 30), fail_codes={"000660"})
    monkeypatch.setattr(daily_price, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    assert HANDLERS["ls.daily_price"] is daily_price.handle
    assert TARGET_PARAMS["ls.daily_price"] == "stock_codes"     # 실패 종목만 재수집 가능
    job = Job(type="ls.daily_price", params={"stock_codes": ["0001A0", "000660"], "from": "1985-01-04", "to": "2026-02-06"})
    with pool.connection() as conn:
        stock_id = insert_stock(conn, "0001A0")
        insert_stock(conn, "000660")
        ctx = JobContext(conn, _started(conn, start_run(conn, job.type, None, job.params)), job, redis_client, ls_settings)
        result = daily_price.handle(ctx, job.params)
        stored = conn.execute("SELECT count(*) FROM daily_price").fetchone()[0]
        listed = conn.execute("SELECT listed_date FROM stock WHERE id = %s", (stock_id,)).fetchone()[0]
        failures = conn.execute("SELECT target_key, tr_id FROM collection_failure").fetchall()
    assert (result.total_count, result.success_count) == (2, 1)
    assert stored == 6 and listed == date(2026, 1, 30)
    assert failures == [("000660", "t8410")]


# ── 백필 넣기: 종류를 번갈아 ───────────────────────────

def test_backfill_interleaves_job_types_per_stock(pool, clean_tables, redis_client, settings):
    with pool.connection() as conn:
        for code in ("000020", "000040", "005930"):
            insert_stock(conn, code)
    queue = JobQueue(redis_client, settings)
    args = argparse.Namespace(types=["ls.investor_flow", "ls.daily_price"], from_date=None, to_date="2026-12-21", limit=2)
    _backfill(args, settings, queue)
    jobs = [Job.from_json(fields["job"]) for _, fields in redis_client.xrange(settings.job_stream)]
    assert [(j.type, j.params["stock_codes"][0]) for j in jobs] == [
        ("ls.investor_flow", "000020"), ("ls.daily_price", "000020"),
        ("ls.investor_flow", "000040"), ("ls.daily_price", "000040")]
    assert {j.type: j.params["from"] for j in jobs} == {"ls.investor_flow": "2004-01-02", "ls.daily_price": "1985-01-04"}


def test_split_flag_larger_than_smallint_is_stored(pool, clean_tables):
    """실측: 005930 2018-05-04 50:1 액면분할 jongchk = 1073745924 (비트 플래그), rate = -98.00 (V3)."""
    bars = parse_rows([row(date(2018, 5, 4), open_=53000, high=53900, low=51800, close=51900,
                           jongchk=1073745924, rate="-98.00")])
    with pool.connection() as conn:
        insert_stock(conn, "005930")
        save(conn, "005930", bars, full_history=False)
        stored = conn.execute("SELECT ls_jongchk, ls_rate FROM daily_price").fetchone()
    assert stored == (1073745924, Decimal("-98.00"))
