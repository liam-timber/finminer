"""투자자별 순매수 (t1717) 파싱·기간 자르기·저장·작업 핸들러 테스트.

가짜 LS 서버(httpx.MockTransport) + 실제 PostgreSQL·Redis 컨테이너.
"""

import json
from datetime import date, timedelta

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import investor_flow
from finminer_collector.investor_flow import INVESTOR_CODES, VALUE_COLUMNS, fetch_range, parse_out_block, save
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.ls import LsClient

# 실측(2026-12-21 005930, KRX)과 같은 모양의 값. 합계 규칙을 만족한다
SAMPLE_VOL = {"0000": 583590, "0001": 1839323, "0002": 1939, "0003": 210664, "0004": 3624, "0005": 4784,
              "0006": 393918, "0007": -118610, "0008": -1112344, "0009": -1790406, "0010": -16482, "0011": 0,
              "0016": -1806888, "0017": -118610, "0018": 3037842}


def _started(conn, run_id):
    """워커처럼 실행 기록(RUNNING)을 먼저 커밋한다 (#133: 대상마다 커밋·실패 대상 롤백이 이 행을 지우지 않게)."""
    conn.commit()
    return run_id


def out_row(d: date, vol: dict[str, int] | None = None, dan: int = 183000) -> dict:
    vol = SAMPLE_VOL if vol is None else vol
    row = {"date": d.strftime("%Y%m%d"), "close": 186200, "sign": "2", "change": 0, "diff": "0.00", "volume": 1}
    for code in INVESTOR_CODES:
        row[f"tjj{code}_vol"] = vol.get(code, 0)
        row[f"tjj{code}_dan"] = (dan if vol.get(code, 0) else 0)
    return row


class FakeT1717:
    """기간 안의 평일을 최근 날짜부터 최대 page_size개 돌려주는 가짜 t1717."""

    def __init__(self, page_size: int = 250, zero_before: date | None = None, fail_codes=()) -> None:
        self.page_size = page_size
        self.zero_before = zero_before
        self.fail_codes = set(fail_codes)
        self.in_blocks: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        block = json.loads(request.content)["t1717InBlock"]
        self.in_blocks.append(block)
        if block["shcode"] in self.fail_codes:
            return httpx.Response(200, json={"rsp_cd": "IGW00121", "rsp_msg": "오류"})
        start = date(int(block["fromdt"][:4]), int(block["fromdt"][4:6]), int(block["fromdt"][6:]))
        end = date(int(block["todt"][:4]), int(block["todt"][4:6]), int(block["todt"][6:]))
        rows, d = [], end
        while d >= start and len(rows) < self.page_size:
            if d.weekday() < 5:
                zero = self.zero_before is not None and d < self.zero_before
                rows.append(out_row(d, vol={} if zero else None))
            d -= timedelta(days=1)
        return httpx.Response(200, json={"rsp_cd": "00000", "t1717OutBlock": rows})


@pytest.fixture()
def ls_settings(settings):
    return settings.model_copy(update={
        "ls_app_key": SecretStr("k"), "ls_app_secret": SecretStr("s"), "ls_base_url": "https://ls.invalid"})


def make_client(redis_client, ls_settings, fake: FakeT1717) -> LsClient:
    http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake.handler))
    client = LsClient(redis_client, ls_settings, http=http)
    client._buckets["t1717"]._limit = RateLimit(capacity=1000, refill_per_sec=1000)  # 테스트에서는 한도 없이
    return client


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE daily_investor_flow, stock, company RESTART IDENTITY CASCADE")


def insert_stock(conn, code, *, listed=None, delisted=None, name="테스트") -> int:
    return conn.execute(
        """INSERT INTO stock (stock_code, isin, name, market, stock_type, listed_date, delisted_date, source)
           VALUES (%s, %s, %s, 'KOSPI', 'COMMON', %s, %s, 'LS') RETURNING id""",
        (code, f"KR7{code}003", name, listed, delisted)).fetchone()[0]


# ── 파싱 ─────────────────────────────────────────────

def test_parse_maps_all_investor_types_and_skips_all_zero_days():
    days = parse_out_block([out_row(date(2026, 12, 21)), out_row(date(2003, 12, 30), vol={})])
    assert [d.trade_date for d in days] == [date(2026, 12, 21)]  # 전부 0인 날은 버림
    day = days[0]
    assert set(day.net_volume) == set(INVESTOR_CODES) and len(INVESTOR_CODES) == 15
    assert day.net_volume["0016"] == -1806888
    assert day.avg_price["0011"] is None   # 단가 0 → NULL
    assert day.avg_price["0008"] == 183000
    assert day.check_sums() == []


def test_check_sums_reports_inconsistent_totals():
    vol = dict(SAMPLE_VOL, **{"0018": 1})
    problems = parse_out_block([out_row(date(2026, 12, 21), vol=vol)])[0].check_sums()
    assert any("tjj0018" in p for p in problems)
    assert any("0이어야" in p for p in problems)


# ── 기간 자르기 ────────────────────────────────────────

def test_fetch_range_splits_window_when_response_is_capped(redis_client, ls_settings):
    fake = FakeT1717(page_size=10)
    client = make_client(redis_client, ls_settings, fake)
    days = fetch_range(client, "005930", date(2026, 11, 2), date(2026, 12, 18))
    weekdays = [date(2026, 11, 2) + timedelta(days=i) for i in range(47)]
    expected = [d for d in weekdays if d.weekday() < 5]
    assert [d.trade_date for d in days] == expected
    assert len(fake.in_blocks) == 4  # 34거래일 / 10
    assert all(b["gubun"] == "0" and b["exchgubun"] == "K" for b in fake.in_blocks)
    assert fake.in_blocks[1]["todt"] < fake.in_blocks[0]["todt"]
    assert all(b["fromdt"] == "20261102" for b in fake.in_blocks)


# ── 저장 ─────────────────────────────────────────────

def test_save_is_idempotent_and_writes_one_row_per_day(pool, clean_tables):
    days = parse_out_block([out_row(date(2026, 12, 18)), out_row(date(2026, 12, 21))])
    with pool.connection() as conn:
        stock_id = insert_stock(conn, "005930")
        save(conn, "005930", days)
        save(conn, "005930", days)  # 재수집해도 중복 없음
        count = conn.execute("SELECT count(*) FROM daily_investor_flow WHERE stock_id = %s", (stock_id,)).fetchone()[0]
        stored = conn.execute(
            """SELECT foreign_total_net, foreign_total_price, state_net, state_price, institution_total_net, source
               FROM daily_investor_flow WHERE trade_date = '2026-12-21'""").fetchone()
    assert count == 2
    assert stored == (-1806888, 183000, 0, None, 3037842, "LS")


def test_save_assigns_rows_to_the_stock_listed_on_that_date(pool, clean_tables):
    """종목코드가 재사용되면 날짜 기준으로 옛 종목과 새 종목에 나눠 저장 (생존자 편향 방지)."""
    days = parse_out_block([out_row(date(2012, 5, 2)), out_row(date(2021, 5, 3))])
    with pool.connection() as conn:
        old_id = insert_stock(conn, "123456", listed=date(2010, 1, 4), delisted=date(2015, 6, 30), name="옛종목")
        new_id = insert_stock(conn, "123456", listed=date(2020, 3, 2), name="새종목")
        save(conn, "123456", days)
        rows = conn.execute("SELECT stock_id, trade_date FROM daily_investor_flow ORDER BY trade_date").fetchall()
    assert rows == [(old_id, date(2012, 5, 2)), (new_id, date(2021, 5, 3))]


def test_table_columns_match_investor_codes(pool):
    """V2 컬럼과 수집기의 투자자 매핑이 어긋나지 않는다 (컬럼을 빠뜨리거나 이름이 틀리면 실패)."""
    with pool.connection() as conn:
        columns = {c for (c,) in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'daily_investor_flow'").fetchall()}
    assert columns == {"stock_id", "trade_date", "source", "collected_at", *VALUE_COLUMNS}
    assert len(VALUE_COLUMNS) == 30


# ── 작업 핸들러 ────────────────────────────────────────

def test_handler_collects_codes_and_records_failures(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    fake = FakeT1717(fail_codes={"000660"})
    monkeypatch.setattr(investor_flow, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    assert HANDLERS["ls.investor_flow"] is investor_flow.handle

    job = Job(type="ls.investor_flow", params={}, target_date="2026-12-21")
    with pool.connection() as conn:
        insert_stock(conn, "005930")
        insert_stock(conn, "000660")
        insert_stock(conn, "000020", delisted=date(2020, 1, 2))  # 그날 폐지된 종목은 대상 아님
        run_id = _started(conn, start_run(conn, job.type, job.target_date_value, job.params))
        ctx = JobContext(conn, run_id, job, redis_client, ls_settings)
        result = investor_flow.handle(ctx, job.params)
        stored = conn.execute("SELECT count(*) FROM daily_investor_flow").fetchone()[0]
        failures = conn.execute("SELECT target_key, tr_id, error_code FROM collection_failure").fetchall()
    assert (result.total_count, result.success_count) == (2, 1)
    assert stored == 1
    assert failures == [("000660", "t1717", "LsApiError")]
    assert {b["shcode"] for b in fake.in_blocks} == {"005930", "000660"}
    assert fake.in_blocks[0]["fromdt"] == fake.in_blocks[0]["todt"] == "20261221"


def test_handler_backfill_skips_days_before_data_exists(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    fake = FakeT1717(zero_before=date(2004, 1, 2))
    monkeypatch.setattr(investor_flow, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    job = Job(type="ls.investor_flow", params={"stock_codes": ["005930"], "from": "2003-12-22", "to": "2004-01-09"})
    with pool.connection() as conn:
        insert_stock(conn, "005930")
        ctx = JobContext(conn, _started(conn, start_run(conn, job.type, None, job.params)), job, redis_client, ls_settings)
        investor_flow.handle(ctx, job.params)
        dates = [d for (d,) in conn.execute(
            "SELECT trade_date FROM daily_investor_flow ORDER BY trade_date").fetchall()]
    assert dates[0] == date(2004, 1, 2) and len(dates) == 6


# ── 합계 불일치 요약 (#89) ───────────────────────────────

import logging  # noqa: E402

from finminer_collector.investor_flow import (  # noqa: E402
    MISMATCH_INSTITUTION_INCLUDES_STATE, MISMATCH_OTHER, log_sum_mismatches,
)


def with_state_in_institution(state: int) -> dict[str, int]:
    """2018-11 이전 LS 형태: 국가 순매수가 기관계와 기타계 둘 다에 들어감. 개별 합은 0 유지(개인으로 상쇄)."""
    return dict(SAMPLE_VOL, **{"0011": state, "0008": SAMPLE_VOL["0008"] - state,
                               "0017": SAMPLE_VOL["0017"] + state, "0018": SAMPLE_VOL["0018"] + state})


def test_mismatch_kinds():
    ok = parse_out_block([out_row(date(2026, 12, 21))])[0]
    # 실측 패턴 (000050 2013-08-07: 기관계 - 개별 합 = -335 = 국가 순매수)
    with_state = parse_out_block([out_row(date(2013, 8, 7), vol=with_state_in_institution(-335))])[0]
    # 기관계만 다른데 차이가 국가와 다름 → 예상 밖
    inst_unknown = parse_out_block([out_row(date(2013, 8, 7), vol=dict(SAMPLE_VOL, **{"0018": SAMPLE_VOL["0018"] - 335}))])[0]
    # 개별 값 자체가 어긋남 (개별 합 ≠ 0)
    broken = parse_out_block([out_row(date(2013, 8, 8), vol=dict(SAMPLE_VOL, **{"0009": SAMPLE_VOL["0009"] + 10}))])[0]
    assert ok.mismatch() is None
    assert with_state.mismatch() == (MISMATCH_INSTITUTION_INCLUDES_STATE, -335)
    assert inst_unknown.mismatch()[0] == MISMATCH_OTHER
    assert broken.mismatch()[0] == MISMATCH_OTHER


def test_mismatches_are_logged_once_per_kind(caplog):
    days = parse_out_block(
        [out_row(date(2013, 8, d), vol=with_state_in_institution(d)) for d in range(5, 10)]
        + [out_row(date(2014, 1, 2), vol=dict(SAMPLE_VOL, **{"0009": SAMPLE_VOL["0009"] + 1}))]
        + [out_row(date(2026, 12, 21))])
    with caplog.at_level(logging.INFO, logger="finminer_collector.investor_flow"):
        counts = log_sum_mismatches("000050", days)
    assert counts == {MISMATCH_INSTITUTION_INCLUDES_STATE: 5, MISMATCH_OTHER: 1}
    records = [r for r in caplog.records if getattr(r, "event", None) == "sum_mismatch"]
    assert len(records) == 2                      # 6일이 어긋나도 종류마다 한 줄
    inst = next(r for r in records if r.kind == MISMATCH_INSTITUTION_INCLUDES_STATE)
    assert (inst.levelno, inst.count, inst.first_date, inst.last_date, inst.max_diff) == \
        (logging.INFO, 5, "2013-08-05", "2013-08-09", 9)
    other = next(r for r in records if r.kind == MISMATCH_OTHER)
    assert other.levelno == logging.WARNING and "2014-01-02" in other.getMessage()


def test_consistent_days_log_nothing(caplog):
    with caplog.at_level(logging.INFO, logger="finminer_collector.investor_flow"):
        assert log_sum_mismatches("005930", parse_out_block([out_row(date(2026, 12, 21))])) == {}
    assert not [r for r in caplog.records if getattr(r, "event", None) == "sum_mismatch"]


def test_daily_job_with_lookback_requests_recent_days(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    """매일 수집: target_date + lookback_days=14 → 종목당 호출 1번에 최근 2주를 받는다 (#95)."""
    fake = FakeT1717()
    monkeypatch.setattr(investor_flow, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    job = Job(type="ls.investor_flow", params={"lookback_days": 14}, target_date="2026-12-23")
    with pool.connection() as conn:
        insert_stock(conn, "005930")
        ctx = JobContext(conn, _started(conn, start_run(conn, job.type, job.target_date_value, job.params)), job, redis_client, ls_settings)
        investor_flow.handle(ctx, job.params)
        days = conn.execute("SELECT count(*) FROM daily_investor_flow").fetchone()[0]
    assert len(fake.in_blocks) == 1
    assert (fake.in_blocks[0]["fromdt"], fake.in_blocks[0]["todt"]) == ("20261209", "20261223")
    assert days == 11   # 2026-12-09 ~ 12-23 평일
