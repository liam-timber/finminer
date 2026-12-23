"""수정주가 계수 (#20): 구간 나누기·이벤트 추정·rate 우선·검증·저장 규칙·작업 핸들러.

실측 사례를 본뜬 합성 데이터 + 가짜 LS 서버(sujung=Y) + 실제 PostgreSQL·Redis 컨테이너.
"""

import json
import logging
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import price_adjustment as pa
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.retry_failures import TARGET_PARAMS
from finminer_collector.runs import start_run
from finminer_collector.sources.ls import LsClient


def weekdays(start: date, n: int) -> list[date]:
    days, d = [], start
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


def series(raw: list[int], events: dict[int, float], start=date(2018, 4, 2)):
    """raw 종가와 {인덱스: ratio} 이벤트로 (날짜, 원, LS 수정) 목록. LS 수정 = round(원 × 뒤 이벤트 곱)."""
    dates = weekdays(start, len(raw))
    out = []
    for i, (d, c) in enumerate(zip(dates, raw)):
        factor = 1.0
        for j, r in events.items():
            if j > i:
                factor *= r
        out.append((d, c, round(c * factor)))
    return out


def days_of(rows):
    return [pa.Day(d, c, a) for d, c, a in rows]


# ── 구간·추정 ───────────────────────────────────────────

def test_split_without_rate_is_inferred_exactly():
    """005930 2018-05-04 50:1 분할 모양 (rate가 없다고 가정): 이전 265만 원대 → 5만 원대."""
    raw = [2650000 + 1000 * (i % 7) for i in range(20)] + [53000 + 100 * (i % 5) for i in range(20)]
    rows = series(raw, {20: 0.02})
    segs = pa.segments(days_of(rows))
    events = pa.inferred_events(segs)
    assert len(segs) == 2 and len(events) == 1
    e = events[0]
    assert e.event_date == rows[20][0] and e.method == pa.METHOD_INFERRED
    assert abs(float(e.ratio) - 0.02) <= float(e.ratio_error) and float(e.ratio_error) < 1e-3


def test_small_event_on_high_price_is_found():
    """035720 2017-07-10 ×0.996 모양: 10만 원대라 1원 반올림보다 훨씬 큰 변화."""
    raw = [100000 + 50 * (i % 9) for i in range(30)]
    rows = series(raw, {15: 0.996})
    events = pa.inferred_events(pa.segments(days_of(rows)))
    assert [e.event_date for e in events] == [rows[15][0]]
    assert abs(float(events[0].ratio) - 0.996) < 1e-4


def test_rounding_noise_alone_makes_no_event():
    """오래된 저가 구간: 수정 종가가 수십 원이라 반올림 흔들림이 크지만 이벤트는 없다."""
    raw = [3000 + 37 * (i % 11) for i in range(60)]
    rows = series(raw, {60: 0.0123})  # 구간 밖(미래) 이벤트 하나 → 전체가 같은 배율
    assert pa.inferred_events(pa.segments(days_of(rows))) == []


def test_one_day_spike_is_dropped():
    rows = series([50000] * 21, {})
    d, c, a = rows[10]
    rows[10] = (d, c, a * 3)  # 그날만 LS 수정 종가가 튐 (자료 오류)
    segs = pa.segments(days_of(rows))
    assert len(segs) == 1 and segs[0].days == 20   # 튄 날만 빠지고 앞뒤가 한 구간


def test_rate_wins_over_inference_and_warns_when_far(caplog):
    d = date(2018, 5, 4)
    rate = pa.rate_event(d, 1073745924, Decimal("-98.00"))
    assert rate.ratio == Decimal("0.0200000000") and rate.ratio_error == 0
    close = pa.Event(d, Decimal("0.0200001"), Decimal("0.0001"), pa.METHOD_INFERRED)
    far = pa.Event(d, Decimal("0.03"), Decimal("0.0001"), pa.METHOD_INFERRED)
    other = pa.Event(date(2019, 1, 2), Decimal("2"), Decimal("0.001"), pa.METHOD_INFERRED)
    with caplog.at_level(logging.WARNING, logger="finminer_collector.price_adjustment"):
        assert pa.combine([rate], [close, other], "005930") == [rate, other]
        assert not caplog.records
        assert pa.combine([rate], [far], "005930") == [rate]
    assert [r.event for r in caplog.records] == ["adjust_rate_mismatch"]


@pytest.mark.parametrize("rate", [None, Decimal("0"), Decimal("-100")])
def test_no_rate_event_without_usable_rate(rate):
    assert pa.rate_event(date(2020, 1, 2), 0, rate) is None


def test_mismatch_check_uses_events_after_each_day():
    rows = series([10000] * 10 + [5000] * 10, {10: 0.5})
    days = days_of(rows)
    event = pa.Event(rows[10][0], Decimal("0.5"), Decimal(0), pa.METHOD_RATE)
    assert pa.mismatches(days, [event], 1.0) == []
    missing = pa.mismatches(days, [], 1.0)          # 이벤트를 빠뜨리면 이전 10일이 전부 다르다
    assert len(missing) == 10 and missing[0][1] == pytest.approx(5000)


# ── DB·작업 ─────────────────────────────────────────────

class FakeT8410Y:
    """sujung=Y 요청에 rows의 LS 수정 종가를 준다. 최근 구간부터 qrycnt개씩, cts_date로 이어 받기."""

    def __init__(self, rows_by_code: dict[str, list[tuple[date, int, int]]]) -> None:
        self.rows = rows_by_code
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        block = json.loads(request.content)["t8410InBlock"]
        self.requests.append(block)
        parse = lambda s: date(int(s[:4]), int(s[4:6]), int(s[6:]))  # noqa: E731
        sdate, edate = parse(block["sdate"]), parse(block["cts_date"] or block["edate"])
        days = [r for r in self.rows.get(block["shcode"], []) if sdate <= r[0] <= edate]
        page = days[-block["qrycnt"]:]
        more = len(days) > len(page)
        cts = (page[0][0] - timedelta(days=1)).strftime("%Y%m%d") if more else ""
        out = [{"date": d.strftime("%Y%m%d"), "open": a, "high": a, "low": a, "close": a, "jdiff_vol": 1,
                "value": 1, "jongchk": 0, "rate": "0.00", "pricechk": 0} for d, _, a in page]
        return httpx.Response(200, headers={"tr_cont": "Y" if more else "N", "tr_cont_key": "0"}, json={
            "rsp_cd": "00000", "t8410OutBlock": {"shcode": block["shcode"], "cts_date": cts}, "t8410OutBlock1": out})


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
        conn.execute("TRUNCATE price_adjustment_event, daily_price, stock, company RESTART IDENTITY CASCADE")


def insert_stock(conn, code) -> int:
    return conn.execute(
        """INSERT INTO stock (stock_code, isin, name, market, stock_type, source)
           VALUES (%s, %s, '테스트', 'KOSPI', 'COMMON', 'LS') RETURNING id""", (code, f"KR7{code}003")).fetchone()[0]


def insert_raw(conn, stock_id, rows, rates: dict[date, str] | None = None) -> None:
    rates = rates or {}
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO daily_price (stock_id, trade_date, close_price, ls_jongchk, ls_rate, source)
               VALUES (%s, %s, %s, %s, %s, 'LS')""",
            [(stock_id, d, c, 1 if d in rates else 0, Decimal(rates.get(d, "0.00"))) for d, c, _ in rows])


def run(conn, redis_client, ls_settings, fake, params):
    job = Job(type=pa.JOB_TYPE, params=params)
    ctx = JobContext(conn, start_run(conn, job.type, None, job.params), job, redis_client, ls_settings)
    return pa.handle(ctx, params)


def stored(conn):
    return conn.execute(
        "SELECT event_date, ratio, method FROM price_adjustment_event ORDER BY event_date").fetchall()


def test_handler_stores_rate_and_inferred_events(pool, clean_tables, redis_client, ls_settings, monkeypatch, caplog):
    """카카오 모양: 앞 이벤트는 rate 없이 ×2.0 (추정), 뒤 이벤트는 rate -79.93 (5:1 분할에 가까움)."""
    raw = [9000 + 10 * (i % 4) for i in range(30)] + [20000 + 10 * (i % 4) for i in range(30)] \
        + [4000 + 5 * (i % 4) for i in range(30)]
    rows = series(raw, {30: 2.0, 60: 0.2007})
    fake = FakeT8410Y({"035720": rows})
    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    monkeypatch.setattr("finminer_collector.daily_price.PAGE_SIZE", 25)  # 연속 조회도 거치게
    assert HANDLERS[pa.JOB_TYPE] is pa.handle and TARGET_PARAMS[pa.JOB_TYPE] == "stock_codes"
    with pool.connection() as conn:
        sid = insert_stock(conn, "035720")
        insert_raw(conn, sid, rows, rates={rows[60][0]: "-79.93"})
        with caplog.at_level(logging.INFO, logger="finminer_collector.price_adjustment"):
            result = run(conn, redis_client, ls_settings, fake,
                         {"stock_codes": ["035720"], "from": "1985-01-04", "to": rows[-1][0].isoformat()})
        events = stored(conn)
    assert (result.total_count, result.success_count) == (1, 1)
    assert all(b["sujung"] == "Y" for b in fake.requests)
    assert [(d, m) for d, _, m in events] == [(rows[30][0], "LS_ADJ_INFERRED"), (rows[60][0], "LS_RATE")]
    assert abs(float(events[0][1]) - 2.0) < 1e-3 and events[1][1] == Decimal("0.2007000000")
    assert not [r for r in caplog.records if getattr(r, "event", None) == "adjust_mismatch"]
    summary = [r for r in caplog.records if getattr(r, "event", None) == "adjust_summary"][0]
    assert (summary.rate_events, summary.inferred_events, summary.mismatch_count) == (1, 1, 0)


def test_upsert_keeps_better_estimate_and_full_history_replaces(pool, clean_tables, redis_client, ls_settings,
                                                                monkeypatch):
    raw = [10000 + 10 * (i % 3) for i in range(40)] + [5000 + 10 * (i % 3) for i in range(40)]
    rows = series(raw, {40: 0.5})
    fake = FakeT8410Y({"000050": rows})
    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    end = rows[-1][0].isoformat()
    with pool.connection() as conn:
        sid = insert_stock(conn, "000050")
        insert_raw(conn, sid, rows)
        run(conn, redis_client, ls_settings, fake, {"stock_codes": ["000050"], "from": "1985-01-04", "to": end})
        (precise,) = conn.execute("SELECT ratio_error FROM price_adjustment_event").fetchone()

        # 매일 수집처럼 이벤트 앞 하루만 보이는 짧은 구간 → 오차가 커서 백필 값을 덮어쓰지 않는다
        run(conn, redis_client, ls_settings, fake,
            {"stock_codes": ["000050"], "from": rows[39][0].isoformat(), "to": rows[45][0].isoformat()})
        assert conn.execute("SELECT ratio_error FROM price_adjustment_event").fetchone()[0] == precise

        # 사라진 추정은 전체 기간 수집이 정리한다
        conn.execute("""INSERT INTO price_adjustment_event (stock_id, event_date, ratio, method, source)
                        VALUES (%s, '1999-01-04', 3, 'LS_ADJ_INFERRED', 'LS')""", (sid,))
        run(conn, redis_client, ls_settings, fake, {"stock_codes": ["000050"], "from": "1985-01-04", "to": end})
        events = stored(conn)
    assert [d for d, _, _ in events] == [rows[40][0]]


def test_mismatch_is_logged_once_per_stock(pool, clean_tables, redis_client, ls_settings, monkeypatch, caplog):
    rows = series([10000] * 20 + [5000] * 20, {20: 0.5})
    fake = FakeT8410Y({"000020": rows})
    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    with pool.connection() as conn:
        sid = insert_stock(conn, "000020")
        # rate가 실제(0.5)와 다르게 -40% → rate를 쓰므로 이벤트 앞 20일이 LS와 어긋난다
        insert_raw(conn, sid, rows, rates={rows[20][0]: "-40.00"})
        with caplog.at_level(logging.WARNING, logger="finminer_collector.price_adjustment"):
            run(conn, redis_client, ls_settings, fake,
                {"stock_codes": ["000020"], "from": "1985-01-04", "to": rows[-1][0].isoformat()})
    events = [r.event for r in caplog.records]
    assert events.count("adjust_rate_mismatch") == 1 and events.count("adjust_mismatch") == 1
    mismatch = next(r for r in caplog.records if r.event == "adjust_mismatch")
    assert mismatch.count == 20 and mismatch.max_diff == pytest.approx(1000.0)
