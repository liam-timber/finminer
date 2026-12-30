"""기준가·수정주가 계수 (#20): t1305 파싱·연속 조회, 기준가 이벤트, rate 대체·검증, 저장, 작업 핸들러.

가짜 LS 서버(t1305) + 실제 PostgreSQL·Redis 컨테이너.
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


def _started(conn, run_id):
    """워커처럼 실행 기록(RUNNING)을 먼저 커밋한다 (#133: 대상마다 커밋·실패 대상 롤백이 이 행을 지우지 않게)."""
    conn.commit()
    return run_id


def weekdays(start: date, n: int) -> list[date]:
    days, d = [], start
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


def t1305_row(d: date, close: int, base: int) -> dict:
    diff = close - base
    sign = "2" if diff > 0 else ("5" if diff < 0 else "3")
    return {"date": d.strftime("%Y%m%d"), "open": close, "high": close, "low": close, "close": close,
            "sign": sign, "change": abs(diff), "diff": "0.00", "volume": 1}


# ── 파싱·순수 계산 ───────────────────────────────────────

def test_parse_signs_change_and_skips_empty_close():
    rows = pa.parse_rows([
        {"date": "20180503", "close": 2650000, "sign": "2", "change": 10000},   # 상승: 기준가 = 종가 - 대비
        {"date": "20180504", "close": 51900, "sign": "5", "change": 1100},      # 하락: 기준가 = 종가 + 대비
        {"date": "20180507", "close": 51900, "sign": "3", "change": 0},
        {"date": "20180508", "close": 0, "sign": "3", "change": 0},
    ])
    assert [(r.trade_date.day, r.close_price, r.base_price) for r in rows] == [
        (3, 2650000, 2640000), (4, 51900, 53000), (7, 51900, 51900)]
    assert pa.signed_change("4", "-300") == -300   # 부호가 붙어 와도 sign 기준


def price(d, close, base=None, rate=None, volume=1000):
    return pa.PriceRow(d, close, base, 0 if rate is None else 1, None if rate is None else Decimal(rate), volume)


def test_base_price_event_is_exact_and_rate_fills_gaps():
    """005930 2018-05-04 50:1 분할: 기준가 53,000 / 전일 종가 2,650,000 = 0.02. 기준가 없는 옛날은 rate로."""
    d = weekdays(date(2018, 4, 30), 6)
    rows = [
        price(d[0], 1000, None, None),
        price(d[1], 1000, None, "-8.97"),              # 기준가 없음 → LS_RATE
        price(d[2], 2650000, 2650000 + 0, None),        # 기준가 = 전일 종가가 아니지만 전일 종가 1000 → 이벤트
        price(d[3], 2650000, 2650000),                  # 평소
        price(d[4], 51900, 53000, "-98.00"),            # 분할
        price(d[5], 52000, 51900),
    ]
    events = pa.events_from(rows, d[1]).events
    assert [(e.event_date, e.method) for e in events] == [
        (d[1], "LS_RATE"), (d[2], "BASE_PRICE"), (d[4], "BASE_PRICE")]
    rate, _, split = events
    assert rate.ratio == Decimal("0.9103000000") and rate.ratio_error > 0
    assert split.ratio == Decimal("0.0200000000") and split.ratio_error == 0
    assert pa.events_from(rows, d[3]).events == [split]     # 구간 앞 날짜는 전일 종가로만 쓴다


def test_rate_decides_when_base_disagrees():
    d = weekdays(date(2003, 8, 18), 5)
    rows = [
        price(d[0], 10000, 10000),
        price(d[1], 9839, 9839, "-1.61"),     # 기준가 9839 / 전일 10000 = 0.9839 = rate → 기준가
        price(d[2], 9839, 9839, "5.00"),      # rate가 있는데 기준가 변화 없음 → rate, 경고
        price(d[3], 6000, 6400, "-34.95"),    # 6400 / 9839 = 0.650473 vs 0.6505 → rate 반올림 범위 안 → 기준가
        price(d[4], 5400, 5400, "-10.00"),    # 5400 / 6000 = 0.9 = rate
    ]
    decision = pa.events_from(rows, d[1])
    assert [(e.event_date, e.method) for e in decision.events] == [
        (d[1], "BASE_PRICE"), (d[2], "LS_RATE"), (d[3], "BASE_PRICE"), (d[4], "BASE_PRICE")]
    assert [x for x, _ in decision.disagreements] == [d[2]]
    far = [price(d[0], 10000, 10000), price(d[1], 9000, 9000, "-1.61")]   # 0.9 vs 0.9839 → rate
    got = pa.events_from(far, d[1])
    assert got.events[0].method == "LS_RATE" and len(got.disagreements) == 1


def test_unflagged_base_difference_only_counts_before_nxt():
    """실측: t1305는 2026-09-15 이후 전일대비가 KRX 기준이 아니라 거의 매일 기준가 ≠ 전일 종가 (LS 표시 없음)."""
    old = weekdays(date(2000, 2, 1), 3)                  # 카카오 2000-02-03 ×2.0 같은 표시 없는 이벤트
    new = weekdays(date(2026, 9, 14), 4)
    rows = [price(old[0], 10000, 10000), price(old[1], 10000, 10000), price(old[2], 5000, 20000),
            price(new[0], 5110, 5000), price(new[1], 5150, 5140), price(new[2], 5110, 5100),
            price(new[3], 1000, 1030, "-80.00")]       # 잡음 구간의 진짜 분할: 1030/5110 ≠ 0.2 → rate
    decision = pa.events_from(rows, old[0])
    assert [(e.event_date, e.method, e.ratio) for e in decision.events] == [
        (old[2], "BASE_PRICE", Decimal("2.0000000000")), (new[3], "LS_RATE", Decimal("0.2000000000"))]
    assert decision.ignored == [new[1], new[2]]


def test_no_trade_day_base_difference_is_ignored():
    """실측 000050 2003-01-06: 거래량 0, 종가 25,650(기세), t1305 전일대비 0 → 기준가 25,650 ≠ 전일 25,850."""
    d = weekdays(date(2003, 1, 3), 3)
    rows = [price(d[0], 25850, 25000), price(d[1], 25650, 25650, volume=0), price(d[2], 25200, 25650, volume=810)]
    decision = pa.events_from(rows, d[1])
    assert decision.events == [] and decision.ignored == [d[1]]
    flagged = [price(d[0], 25850, 25850), price(d[1], 12825, 12925, "-50.00", volume=0)]   # 표시가 있으면 거래량 0이어도 rate와 맞춰 봄 (0.5 일치)
    assert [e.method for e in pa.events_from(flagged, d[1]).events] == ["BASE_PRICE"]


def test_unflagged_small_base_difference_is_not_an_event():
    """#162 실측 014160 2002-10: 주가 16~21원, 기준가가 전일 종가와 1원 달라 1.0667 같은 가짜 이벤트가 거의 매일."""
    d = weekdays(date(2002, 10, 7), 5)
    rows = [price(d[0], 15, 15), price(d[1], 16, 16),     # 기준가 16 = 전일 15 + 1원 → 무시
            price(d[2], 18, 18),                          # + 2원 → 무시
            price(d[3], 21, 21),                          # + 3원 → 이벤트 (2원 초과)
            price(d[4], 20, 22, "4.76")]                  # LS 표시가 있으면 1원이어도 rate와 맞춰 봄
    decision = pa.events_from(rows, d[1])
    assert [(e.event_date, e.method) for e in decision.events] == [(d[3], "BASE_PRICE"), (d[4], "BASE_PRICE")]
    assert decision.ignored == [d[1], d[2]]


def flagged_price(d, close, base, rate, jongchk):
    return pa.PriceRow(d, close, base, jongchk, Decimal(rate), 1000)


def test_flagged_small_difference_without_reason_bit_is_not_an_event():
    """#164 실측 014160 2002-10-08: 15원 → 기준가 16원, LS rate 6.67%·수정구분 0x40000000 (사유 비트 없음)."""
    d = weekdays(date(2002, 10, 7), 5)
    rows = [price(d[0], 15, 15),
            flagged_price(d[1], 16, 16, "6.67", 0x40000000),     # 사유 없음 + 1원 → 무시
            flagged_price(d[2], 18, 18, "12.50", 0x40000050),    # 0x50도 아래 4비트 0 + 2원 → 무시
            flagged_price(d[3], 19, 19, "5.56", 0x40000001),     # 권리락 비트 → 이벤트 (저가주 실제 권리락)
            flagged_price(d[4], 10, 10, "-47.37", 0x40000000)]   # 9원 차이 → 사유 비트 없어도 이벤트
    decision = pa.events_from(rows, d[1])
    assert [e.event_date for e in decision.events] == [d[3], d[4]]
    assert decision.ignored == [d[1], d[2]]


def test_rate_disagreement_still_uses_rate_even_for_small_difference():
    """기준가는 1원 차이인데 LS rate는 -50%: 기준가 자료가 틀린 것으로 보고 rate (이 규칙과 상관없이)."""
    d = weekdays(date(2003, 3, 3), 2)
    rows = [price(d[0], 20, 20), flagged_price(d[1], 10, 21, "-50.00", 0x40000000)]
    decision = pa.events_from(rows, d[1])
    assert [(e.method, e.ratio) for e in decision.events] == [("LS_RATE", Decimal("0.5000000000"))]


# ── LS 비율 검증 (#170) ─────────────────────────────────

def test_ls_rate_that_does_not_move_the_price_is_dropped():
    """실측 014160 1995-12-13: rate 2167.50% (비율 22.675)인데 1,323 → 1,211원 (×0.915). 가짜 이벤트."""
    d = weekdays(date(1995, 12, 12), 3)
    rows = [price(d[0], 1323), price(d[1], 1211, rate="2167.50"), price(d[2], 1200)]
    decision = pa.events_from(rows, d[1])
    assert decision.events == [] and decision.breaks == []
    assert [x for x, _ in decision.rejected] == [d[1]]


def test_wrong_ls_rate_on_a_real_move_becomes_series_break():
    """실측 014160 2001-05-28: 감자인데 rate 20100% (비율 202), 실제 40 → 371원 (×9.3). 그날부터 수정주가."""
    d = weekdays(date(2001, 5, 25), 3)
    rows = [price(d[0], 40), price(d[1], 371, rate="20100.00"), price(d[2], 380)]
    decision = pa.events_from(rows, d[1])
    assert [(e.event_date, e.method, e.ratio, e.ls_rate) for e in decision.events] == [
        (d[1], "SERIES_BREAK", Decimal("1.0000000000"), Decimal("20100.00"))]
    assert [x for x, _ in decision.breaks] == [d[1]] and decision.rejected == []


def test_capital_reduction_relisting_day_keeps_ls_rate():
    """감자 재상장 첫날은 기준가 대비 크게 움직인다: 000270 1999-03-05 gap 0.531, 028300 2005-06-01 gap 1.624."""
    d = weekdays(date(1999, 3, 4), 2)
    down = pa.events_from([price(d[0], 1070), price(d[1], 9100, rate="1500.90")], d[1])
    up = pa.events_from([price(d[0], 1730), price(d[1], 14050, rate="400.00")], d[1])
    assert [(e.method, e.ratio) for e in down.events] == [("LS_RATE", Decimal("16.0090000000"))]
    assert [(e.method, e.ratio) for e in up.events] == [("LS_RATE", Decimal("5.0000000000"))]
    assert down.rejected == down.breaks == up.rejected == up.breaks == []


def test_base_ratio_is_used_when_ls_rate_is_rejected_but_base_matches():
    d = weekdays(date(2003, 6, 2), 2)
    decision = pa.events_from([price(d[0], 10000, 10000), price(d[1], 5100, 5000, "900.00")], d[1])
    assert [(e.method, e.ratio) for e in decision.events] == [("BASE_PRICE", Decimal("0.5000000000"))]
    assert [x for x, _ in decision.rejected] == [d[1]] and len(decision.disagreements) == 1


def test_no_trade_day_ls_rate_is_not_checked():
    """거래량 0이면 종가가 기세라 맞춰 볼 수 없다: 그대로 쓴다."""
    d = weekdays(date(1999, 4, 7), 2)
    decision = pa.events_from([price(d[0], 439), price(d[1], 395, rate="2057.10", volume=0)], d[1])
    assert [e.method for e in decision.events] == ["LS_RATE"] and decision.rejected == []


# ── 이전상장일 (#185) ──────────────────────────────────

def test_listing_day_base_price_is_not_an_event():
    """실측 232830 2023-06-29: 코넥스 종가 7,570 → 코스닥 첫날 기준가 3,000(공모가). 이벤트가 아니다."""
    d = weekdays(date(2023, 6, 27), 4)
    rows = [price(d[0], 7100, 7100), price(d[1], 7570, 7100), price(d[2], 9150, 3000), price(d[3], 8000, 9150)]
    assert [e.event_date for e in pa.events_from(rows, d[1]).events] == [d[2]]     # 판단 없으면 지금까지처럼 이벤트
    decision = pa.events_from(rows, d[1], listing_date=d[2])
    assert decision.events == [] and decision.listings == [d[2]]


# ── 가짜 LS 서버 ────────────────────────────────────────

class FakeT1305:
    """최근부터 cnt개씩. 다음 페이지는 OutBlock.date(이번 페이지 가장 이른 날의 전날)를 InBlock.date로."""

    def __init__(self, rows_by_code: dict[str, list[dict]], fail_codes=()) -> None:
        self.rows = {c: sorted(r, key=lambda x: x["date"]) for c, r in rows_by_code.items()}
        self.fail_codes = set(fail_codes)
        self.requests: list[tuple[dict, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        block = json.loads(request.content)["t1305InBlock"]
        self.requests.append((block, request.headers["tr_cont"]))
        if block["shcode"] in self.fail_codes:
            return httpx.Response(200, json={"rsp_cd": "IGW00121", "rsp_msg": "오류"})
        rows = [r for r in self.rows.get(block["shcode"], []) if not block["date"] or r["date"] <= block["date"]]
        page = rows[-block["cnt"]:]
        more = len(rows) > len(page)
        nxt = (date(int(page[0]["date"][:4]), int(page[0]["date"][4:6]), int(page[0]["date"][6:]))
               - timedelta(days=1)).strftime("%Y%m%d") if more else ""
        return httpx.Response(200, headers={"tr_cont": "Y" if more else "N", "tr_cont_key": "k" if more else ""},
                              json={"rsp_cd": "00000", "t1305OutBlock": {"date": nxt, "cnt": len(page)},
                                    "t1305OutBlock1": list(reversed(page))})   # 최근부터


@pytest.fixture()
def ls_settings(settings):
    return settings.model_copy(update={
        "ls_app_key": SecretStr("k"), "ls_app_secret": SecretStr("s"), "ls_base_url": "https://ls.invalid"})


def make_client(redis_client, ls_settings, fake) -> LsClient:
    http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake.handler))
    client = LsClient(redis_client, ls_settings, http=http)
    client._buckets["t1305"]._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    return client


def test_fetch_range_pages_back_until_start(redis_client, ls_settings, monkeypatch):
    monkeypatch.setattr(pa, "PAGE_SIZE", 10)
    days = weekdays(date(2026, 10, 1), 60)
    fake = FakeT1305({"005930": [t1305_row(d, 100, 100) for d in days]})
    got = pa.fetch_range(make_client(redis_client, ls_settings, fake), "005930", days[25], days[40])
    assert [r.trade_date for r in got] == days[25:41]
    assert len(fake.requests) == 4                      # 60일 중 최근부터 10개씩, 25번째 날이 나오면 멈춤
    assert fake.requests[0][1] == "N" and fake.requests[1][1] == "Y" and fake.requests[1][0]["date"]
    assert all(b["exchgubun"] == "K" and b["dwmcode"] == 1 for b, _ in fake.requests)


# ── DB·작업 ─────────────────────────────────────────────

@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE price_adjustment_event, daily_price, stock, company RESTART IDENTITY CASCADE")


def insert_stock(conn, code) -> int:
    return conn.execute(
        """INSERT INTO stock (stock_code, isin, name, market, stock_type, source)
           VALUES (%s, %s, '테스트', 'KOSPI', 'COMMON', 'LS') RETURNING id""", (code, f"KR7{code}003")).fetchone()[0]


def insert_raw(conn, stock_id, closes: list[tuple[date, int]], rates: dict[date, str] | None = None) -> None:
    rates = rates or {}
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO daily_price (stock_id, trade_date, close_price, ls_jongchk, ls_rate, source)
               VALUES (%s, %s, %s, %s, %s, 'LS')""",
            [(stock_id, d, c, 1 if d in rates else 0, Decimal(rates.get(d, "0.00"))) for d, c in closes])


def run(conn, redis_client, ls_settings, params):
    job = Job(type=pa.JOB_TYPE, params=params)
    ctx = JobContext(conn, _started(conn, start_run(conn, job.type, None, job.params)), job, redis_client, ls_settings)
    return pa.handle(ctx, params)


def kakao_like():
    """앞: rate 표시 없는 ×2 이벤트 (기준가로만 보임), 뒤: 5:1 분할 (rate -79.93, 기준가 비율 0.2007)."""
    days = weekdays(date(2000, 1, 3), 30)
    closes = [10000] * 10 + [5000] * 10 + [1003] * 10
    bases = [10000] * 10 + [20000] + [5000] * 9 + [1003.5] + [1003] * 9
    # 실제 기준가는 정수: 10일째 5000 → 기준가 20000이면 ratio 2.0, 20일째 5000 → 기준가 1003.5는 안 되므로 1004
    bases[20] = 1004
    return days, closes, [int(b) for b in bases]


def test_handler_saves_base_price_and_events(pool, clean_tables, redis_client, ls_settings, monkeypatch, caplog):
    days, closes, bases = kakao_like()
    fake = FakeT1305({"035720": [t1305_row(d, c, b) for d, c, b in zip(days, closes, bases)]})
    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    assert HANDLERS[pa.JOB_TYPE] is pa.handle and TARGET_PARAMS[pa.JOB_TYPE] == "stock_codes"
    with pool.connection() as conn:
        sid = insert_stock(conn, "035720")
        insert_raw(conn, sid, list(zip(days, closes)), rates={days[20]: "-79.92"})
        with caplog.at_level(logging.INFO, logger="finminer_collector.price_adjustment"):
            result = run(conn, redis_client, ls_settings,
                         {"stock_codes": ["035720"], "from": "1985-01-04", "to": days[-1].isoformat()})
        saved = conn.execute("SELECT count(*) FROM daily_price WHERE base_price IS NOT NULL").fetchone()[0]
        events = conn.execute("SELECT event_date, ratio, method, ls_rate FROM price_adjustment_event ORDER BY 1").fetchall()
    assert (result.total_count, result.success_count) == (1, 1)
    assert saved == 30
    assert events == [(days[10], Decimal("2.0000000000"), "BASE_PRICE", None),
                      (days[20], Decimal("0.2008000000"), "BASE_PRICE", Decimal("-79.92"))]
    summary = next(r for r in caplog.records if getattr(r, "event", None) == "adjust_summary")
    assert (summary.base_events, summary.rate_events, summary.mismatch_count, summary.count) == (2, 0, 0, 0)


def test_close_mismatch_keeps_base_empty_and_falls_back_to_rate(pool, clean_tables, redis_client, ls_settings,
                                                               monkeypatch, caplog):
    days = weekdays(date(1990, 1, 2), 5)
    closes = [1000, 1000, 500, 500, 500]
    t1305 = [t1305_row(d, c, b) for d, c, b in zip(days, closes, [1000, 1000, 500, 500, 500])]
    t1305[2] = t1305_row(days[2], 999, 500)       # 이벤트 날 t1305 종가가 원주가와 다름 → 기준가 저장 안 함
    fake = FakeT1305({"000040": t1305})
    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    with pool.connection() as conn:
        sid = insert_stock(conn, "000040")
        insert_raw(conn, sid, list(zip(days, closes)), rates={days[2]: "-50.00"})
        with caplog.at_level(logging.WARNING, logger="finminer_collector.price_adjustment"):
            run(conn, redis_client, ls_settings, {"stock_codes": ["000040"], "from": "1985-01-04", "to": "1990-12-31"})
        base = conn.execute("SELECT base_price FROM daily_price WHERE trade_date = %s", (days[2],)).fetchone()[0]
        events = conn.execute("SELECT event_date, ratio, method FROM price_adjustment_event").fetchall()
    assert base is None
    assert events == [(days[2], Decimal("0.5000000000"), "LS_RATE")]
    assert [r.event for r in caplog.records] == ["base_close_mismatch"]


def test_rerun_replaces_events_in_range_only(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    days, closes, bases = kakao_like()
    fake = FakeT1305({"035720": [t1305_row(d, c, b) for d, c, b in zip(days, closes, bases)]})
    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    with pool.connection() as conn:
        sid = insert_stock(conn, "035720")
        insert_raw(conn, sid, list(zip(days, closes)))
        conn.execute("""INSERT INTO price_adjustment_event (stock_id, event_date, ratio, method, source)
                        VALUES (%s, %s, 3, 'LS_RATE', 'LS'), (%s, '1999-01-04', 3, 'LS_RATE', 'LS')""", (sid, days[5], sid))
        # 매일 수집처럼 짧은 구간: 구간 첫날의 전일 종가는 구간 앞에서 읽는다
        run(conn, redis_client, ls_settings,
            {"stock_codes": ["035720"], "from": days[5].isoformat(), "to": days[-1].isoformat()})
        events = conn.execute("SELECT event_date FROM price_adjustment_event ORDER BY 1").fetchall()
    assert [d for (d,) in events] == [date(1999, 1, 4), days[10], days[20]]   # 구간 밖은 그대로, 구간 안 가짜는 지워짐


def test_no_fetch_rebuilds_events_from_stored_prices_without_ls(pool, clean_tables, redis_client, ls_settings,
                                                                 monkeypatch, caplog):
    """규칙이 바뀌면 t1305 없이 저장된 원주가·기준가·LS rate로 이벤트만 다시 만든다 (#170 배포 때 전 기간)."""
    def no_client(ctx):
        raise AssertionError("no_fetch인데 LS 클라이언트를 만듦")
    monkeypatch.setattr(pa, "client_factory", no_client)
    days = weekdays(date(1995, 12, 11), 6)
    closes = [1300, 1323, 1211, 1200, 40, 371]
    with pool.connection() as conn:
        sid = insert_stock(conn, "014160")
        insert_raw(conn, sid, list(zip(days, closes)), rates={days[2]: "2167.50", days[5]: "20100.00"})
        conn.execute("""INSERT INTO price_adjustment_event (stock_id, event_date, ratio, method, ls_rate, source)
                        VALUES (%s, %s, 22.675, 'LS_RATE', 2167.50, 'LS'), (%s, %s, 202, 'LS_RATE', 20100.00, 'LS')""",
                     (sid, days[2], sid, days[5]))
        with caplog.at_level(logging.INFO, logger="finminer_collector.price_adjustment"):
            result = run(conn, redis_client, ls_settings,
                         {"stock_codes": ["014160"], "from": "1985-01-04", "to": days[-1].isoformat(), "no_fetch": True})
        events = conn.execute("SELECT event_date, ratio, method FROM price_adjustment_event ORDER BY 1").fetchall()
    assert (result.total_count, result.success_count) == (1, 1)
    # days[4]: 1200 → 40원은 표시 없는 원주가 변화라 이벤트가 아니다 (기준가 없음). days[5]만 시작일
    assert events == [(days[5], Decimal("1.0000000000"), "SERIES_BREAK")]
    logged = [r.event for r in caplog.records if getattr(r, "event", "").startswith("adjust_")]
    assert logged == ["adjust_rate_rejected", "adjust_series_break", "adjust_summary"]
    summary = caplog.records[-1]
    assert (summary.rejected_count, summary.break_count) == (1, 1)


def fsc(conn, isin, rows):
    conn.cursor().executemany("""INSERT INTO daily_price_fsc (isin, trade_date, stock_code, name, market, close_price, source)
                        VALUES (%s, %s, %s, 'x', %s, 1, 'DATA_GO_KR')""", [(isin, d, isin[3:9], m) for d, m in rows])


def test_main_listing_date_uses_fsc_markets(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    """코넥스 → 코스닥은 이전상장일, 장외(시세 없음) → 코스닥도, 거래정지 뒤 재개·출처 시작 전은 아니다."""
    monkeypatch.setattr(pa, "client_factory", lambda ctx: (_ for _ in ()).throw(AssertionError("LS 호출")))
    d = weekdays(date(2023, 6, 26), 5)
    with pool.connection() as conn:
        konex, otc, halted, old = (insert_stock(conn, c) for c in ("232830", "096250", "005930", "000660"))
        other = "KR7999999003"   # 시장 전체 자료가 그날 있음을 보여 주는 다른 종목
        fsc(conn, other, [(x, "KOSPI") for x in d])
        fsc(conn, "KR7232830003", [(d[0], "KONEX"), (d[1], "KONEX"), (d[2], "KONEX"), (d[3], "KOSDAQ"), (d[4], "KOSDAQ")])
        fsc(conn, "KR7096250003", [(d[3], "KOSDAQ"), (d[4], "KOSDAQ")])
        fsc(conn, "KR7005930003", [(d[0], "KOSPI"), (d[3], "KOSPI"), (d[4], "KOSPI")])        # d[1]·d[2] 거래정지
        fsc(conn, "KR7000660003", [(date(2020, 1, 2), "KOSPI")])
        for sid in (konex, otc, halted):
            insert_raw(conn, sid, [(x, 1000) for x in d])
        insert_raw(conn, old, [(date(2019, 12, 30), 1000), (date(2020, 1, 2), 1000)])
        rows = pa.load_prices(conn, [konex, otc, halted, old], date(2019, 1, 1), d[-1])
        got = {sid: pa.main_listing_date(conn, sid, rows[sid]) for sid in (konex, otc, halted, old)}
        conn.rollback()
    assert got == {konex: d[3], otc: d[3], halted: None, old: None}


def test_failure_is_recorded(pool, clean_tables, redis_client, ls_settings, monkeypatch):
    fake = FakeT1305({}, fail_codes={"000660"})
    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    with pool.connection() as conn:
        insert_stock(conn, "000660")
        result = run(conn, redis_client, ls_settings, {"stock_codes": ["000660"], "from": "2026-01-02", "to": "2026-01-30"})
        failures = conn.execute("SELECT target_key, tr_id FROM collection_failure").fetchall()
    assert (result.total_count, result.success_count) == (1, 0)
    assert failures == [("000660", "t1305")]


def test_each_stock_is_committed_so_an_aborted_job_keeps_finished_stocks(pool, clean_tables, redis_client, ls_settings,
                                                                          monkeypatch):
    """#133: 종목마다 커밋한다. 작업이 중간에 끊겨도(배포·VM 종료) 앞서 끝난 종목은 남는다."""
    days, closes, bases = kakao_like()
    fake = FakeT1305({"035720": [t1305_row(d, c, b) for d, c, b in zip(days, closes, bases)]})

    class Killed(BaseException):   # 종목별 except Exception에 안 잡힘 = 워커가 죽는 것과 같음
        pass

    real_fetch = pa.fetch_range

    def fetch_or_die(client, code, start, end):
        if code == "000660":
            raise Killed()
        return real_fetch(client, code, start, end)

    monkeypatch.setattr(pa, "client_factory", lambda ctx: make_client(redis_client, ls_settings, fake))
    monkeypatch.setattr(pa, "fetch_range", fetch_or_die)
    with pool.connection() as conn:
        sid = insert_stock(conn, "035720")
        other = insert_stock(conn, "000660")
        insert_raw(conn, sid, list(zip(days, closes)))
        insert_raw(conn, other, list(zip(days, closes)))
        conn.commit()
        with pytest.raises(Killed):
            run(conn, redis_client, ls_settings,
                {"stock_codes": ["035720", "000660"], "from": "1985-01-04", "to": days[-1].isoformat()})
        conn.rollback()   # 워커가 죽으면 커밋 안 된 부분은 사라진다
    with pool.connection() as fresh:   # 다른 연결에서 봐도 첫 종목은 저장돼 있다
        saved = fresh.execute("SELECT count(*) FROM daily_price WHERE stock_id = %s AND base_price IS NOT NULL",
                              (sid,)).fetchone()[0]
        events = fresh.execute("SELECT count(*) FROM price_adjustment_event WHERE stock_id = %s", (sid,)).fetchone()[0]
    assert saved == 30 and events == 2
