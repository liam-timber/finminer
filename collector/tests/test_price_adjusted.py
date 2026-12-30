"""수정주가·총수익 지수 (#159): 계산식, 분할·배당, 증분과 전체 계산이 같은지, 지문이 바뀌면 전체."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from finminer_collector import price_adjusted as pa
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.runs import start_run

D = Decimal


def price(d, close, *, volume=1000):
    return pa.Price(d, close, close, close, close, volume)


def test_split_and_dividend_returns_and_index():
    # 1/2 10,000원 → 1/3 10,500원 (배당락 500원 받고 그대로면 수익 = (10,000+500)/10,000)
    # 1/4 50:1 분할 (ratio 0.02): 210원 = 10,500 × 0.02 → 수익 0
    prices = [price(date(2026, 1, 2), 10_000), price(date(2026, 1, 5), 10_000),
              price(date(2026, 1, 6), 210), price(date(2026, 1, 7), 231)]
    events = [(date(2026, 1, 6), D("0.02"))]
    dividends = [(date(2026, 1, 5), D(500))]
    rows = pa.compute(prices, events, dividends)
    assert [r.adjust_factor for r in rows] == [D("0.02"), D("0.02"), D(1), D(1)]
    assert [r.adj_close for r in rows] == [D(200), D(200), D(210), D(231)]
    assert [r.adj_volume for r in rows] == [50_000, 50_000, 1000, 1000]          # 거래량 ÷ factor
    assert rows[0].daily_return is None and rows[0].total_return_index == 1
    assert rows[1].cash_dividend == 500 and rows[1].daily_return == D("0.05")   # (10,000 + 500) / 10,000 − 1
    assert rows[2].daily_return == D("0.05")                                    # 210 / (10,000 × 0.02) − 1
    assert rows[3].daily_return == D("0.1")
    assert rows[3].total_return_index == D("1.05") * D("1.05") * D("1.1")


def test_dividend_on_non_trading_ex_date_goes_to_next_trading_day_and_before_first_day_is_ignored():
    prices = [price(date(2026, 1, 5), 1000), price(date(2026, 1, 7), 1000)]
    dividends = [(date(2026, 1, 2), D(99)),   # 첫날 전: 반영할 가격이 없다
                 (date(2026, 1, 6), D(10))]   # 그 종목이 거래하지 않은 날 → 다음 거래일
    rows = pa.compute(prices, [], dividends)
    assert rows[0].cash_dividend is None and rows[1].cash_dividend == 10
    assert rows[1].daily_return == D("0.01")


def test_zero_previous_close_keeps_index():
    rows = pa.compute([price(date(2026, 1, 5), 0), price(date(2026, 1, 6), 100)], [], [])
    assert rows[1].daily_return is None and rows[1].total_return_index == 1


# ── 작업 ──────────────────────────────────────────────

@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE daily_price_adjusted, price_adjusted_state, price_adjustment_event, dividend, "
                     "daily_price, stock, company RESTART IDENTITY CASCADE")


def seed(conn, days=120):
    sid = conn.execute("""INSERT INTO stock (stock_code, isin, name, market, stock_type, source)
                          VALUES ('005930', 'KR7005930003', '삼성전자', 'KOSPI', 'COMMON', 'LS') RETURNING id""").fetchone()[0]
    d, close, n = date(2026, 1, 2), 50_000, 0
    while n < days:
        if d.weekday() < 5:
            conn.execute("""INSERT INTO daily_price (stock_id, trade_date, open_price, high_price, low_price, close_price,
                                                     volume, source) VALUES (%s, %s, %s, %s, %s, %s, 100, 'LS')""",
                         (sid, d, close, close, close, close))
            close += 100 if n % 3 else -50
            n += 1
        d += timedelta(days=1)
    conn.execute("""INSERT INTO price_adjustment_event (stock_id, event_date, ratio, ratio_error, method, source)
                    VALUES (%s, '2026-02-02', 0.5, 0, 'BASE_PRICE', 'LS')""", (sid,))
    conn.execute("""INSERT INTO dividend (stock_id, fiscal_year, dividend_kind, dividend_type, record_date,
                                          ex_dividend_date, dividend_per_share, source)
                    VALUES (%s, 2026, 'QUARTERLY', 'CASH', '2026-03-31', '2026-03-30', 361, 'DATA_GO_KR')""", (sid,))
    conn.commit()
    return sid


def run(conn, redis_client, settings, params=None):
    job = Job(type=pa.JOB_TYPE, params=params or {})
    run_id = start_run(conn, job.type, None, job.params)
    conn.commit()
    return pa.handle(JobContext(conn, run_id, job, redis_client, settings), job.params)


def stored(conn):
    return conn.execute(f"SELECT {', '.join(pa.COLUMNS)} FROM daily_price_adjusted ORDER BY trade_date").fetchall()


def test_handler_full_then_recent_matches_full(pool, clean_tables, redis_client, settings):
    assert HANDLERS[pa.JOB_TYPE] is pa.handle
    with pool.connection() as conn:
        sid = seed(conn)
        run(conn, redis_client, settings)
        first = stored(conn)
        # 다음 날 일봉이 하나 더 들어옴 → 최근 구간만 다시 (#171: 새 날만으로는 전체를 다시 하지 않음)
        last = first[-1][0]
        conn.execute("""INSERT INTO daily_price (stock_id, trade_date, open_price, high_price, low_price, close_price,
                                                 volume, source) VALUES (%s, %s, 1, 1, 1, 60000, 100, 'LS')""",
                     (sid, last + timedelta(days=3)))
        conn.commit()
        assert pa.process(conn, sid)[0] == "recent"
        conn.commit()
        after_new_day = stored(conn)
        assert pa.process(conn, sid)[0] == "recent"                 # 입력이 그대로면 최근 45일만
        conn.commit()
        assert stored(conn) == after_new_day                        # 증분 결과 = 전체 결과
        run(conn, redis_client, settings, {"full": True})
        assert stored(conn) == after_new_day
    assert len(first) == 120 and len(after_new_day) == 121
    assert after_new_day[:-1] == first                               # 앞선 행은 그대로
    by_date = {r[0]: r for r in first}
    assert by_date[date(2026, 1, 30)][1] == D("0.5") and by_date[date(2026, 2, 2)][1] == 1   # 분할 전날까지 0.5
    assert by_date[date(2026, 3, 30)][7] == 361                                              # 배당락일에 현금배당


def test_dividend_change_triggers_full_recompute(pool, clean_tables, redis_client, settings):
    with pool.connection() as conn:
        sid = seed(conn)
        run(conn, redis_client, settings)
        before = {r[0]: r for r in stored(conn)}
        conn.execute("UPDATE dividend SET dividend_per_share = 400 WHERE stock_id = %s", (sid,))
        conn.commit()
        assert pa.process(conn, sid)[0] == "full"
        conn.commit()
        after = {r[0]: r for r in stored(conn)}
    assert after[date(2026, 3, 30)][7] == 400
    assert after[date(2026, 3, 30)][9] > before[date(2026, 3, 30)][9]       # 지수가 올라감
    assert after[date(2026, 3, 27)] == before[date(2026, 3, 27)]             # 배당락 전날까지 그대로


def test_only_changes_before_recent_window_trigger_full(pool, clean_tables, redis_client, settings):
    """#171: 최근 45일 안의 변화(새 배당·일봉 정정)는 최근만, 그 앞의 변화(옛 일봉 추가·새 수정 이벤트)는 전체."""
    with pool.connection() as conn:
        sid = seed(conn)
        run(conn, redis_client, settings)
        last = stored(conn)[-1][0]
        recent_day = last - timedelta(days=7)
        conn.execute("""INSERT INTO dividend (stock_id, fiscal_year, dividend_kind, dividend_type, record_date,
                                              ex_dividend_date, dividend_per_share, source)
                        VALUES (%s, 2026, 'QUARTERLY', 'CASH', %s, %s, 100, 'DATA_GO_KR')""", (sid, last, recent_day))
        conn.execute("UPDATE daily_price SET close_price = close_price + 10 WHERE stock_id = %s AND trade_date = %s",
                     (sid, last))
        conn.commit()
        assert pa.process(conn, sid)[0] == "recent"           # 최근 배당·최근 정정 → 최근만
        conn.commit()
        recent_rows = stored(conn)
        assert pa.process(conn, sid, full=True)[0] == "full"
        conn.commit()
        assert stored(conn) == recent_rows                    # 최근만 다시 한 결과 = 전체 결과
        conn.execute("""INSERT INTO daily_price (stock_id, trade_date, open_price, high_price, low_price, close_price,
                                                 volume, source) VALUES (%s, '2025-12-30', 1, 1, 1, 49000, 100, 'LS')""",
                     (sid,))                                  # 옛 구간 백필
        conn.commit()
        assert pa.process(conn, sid)[0] == "full"
        conn.commit()
        conn.execute("""INSERT INTO price_adjustment_event (stock_id, event_date, ratio, ratio_error, method, source)
                        VALUES (%s, %s, 2, 0, 'BASE_PRICE', 'LS')""", (sid, last))   # 최근 새 이벤트도 과거 전체를 바꿈
        conn.commit()
        assert pa.process(conn, sid)[0] == "full"


# ── 한 번에 하나만 (#183) ──────────────────────────────

def test_series_break_starts_the_adjusted_series(pool, clean_tables, redis_client, settings):
    """#170: SERIES_BREAK가 생기면 그 종목 전체를 다시, 그날부터 (그날 지수 1). 앞의 틀린 비율은 쓰지 않는다."""
    with pool.connection() as conn:
        sid = seed(conn)
        run(conn, redis_client, settings)
        assert stored(conn)[0][0] == date(2026, 1, 2)
        conn.execute("""INSERT INTO price_adjustment_event (stock_id, event_date, ratio, ratio_error, method, source)
                        VALUES (%s, '2026-01-20', 202, 0, 'LS_RATE', 'LS'), (%s, '2026-03-02', 1, 0, 'SERIES_BREAK', 'LS')""",
                     (sid, sid))
        conn.commit()
        assert pa.process(conn, sid)[0] == "full"
        conn.commit()
        rows = stored(conn)
        assert pa.process(conn, sid)[0] == "recent"                  # 다음 날은 최근만, 결과 그대로
        conn.commit()
        assert stored(conn) == rows
    assert rows[0][0] == date(2026, 3, 2)
    assert rows[0][1] == 1 and rows[0][8] is None and rows[0][9] == 1   # 계수 1, 첫날 수익률 없음, 지수 1
    assert all(r[1] == 1 for r in rows)                                  # 시작일 앞의 202·0.5는 곱하지 않는다
    assert {r[0]: r for r in rows}[date(2026, 3, 30)][7] == 361          # 시작일 뒤 배당은 그대로


def test_second_run_defers_while_first_is_running(pool, clean_tables, redis_client, settings):
    from finminer_collector.jobqueue import DeferJob
    from finminer_collector.retry_failures import TARGET_PARAMS
    assert TARGET_PARAMS["calc.price_adjusted"] == "stock_codes"     # 재수집은 실패 종목만
    assert TARGET_PARAMS["dart.financial"] == "corp_codes"
    with pool.connection() as holder, pool.connection() as conn:
        seed(conn)
        holder.execute("SELECT pg_advisory_lock(%s)", (pa.LOCK_KEY,))   # 다른 계산이 실행 중
        with pytest.raises(DeferJob, match="실행 중"):
            run(conn, redis_client, settings)
        holder.execute("SELECT pg_advisory_unlock(%s)", (pa.LOCK_KEY,))
        conn.rollback()
        result = run(conn, redis_client, settings)                      # 끝나면 정상으로 돈다
        assert result.success_count == 1
        assert not holder.execute("SELECT pg_try_advisory_lock(%s)", (pa.LOCK_KEY,)).fetchone()[0] is False  # 잠금이 풀려 있음
        holder.execute("SELECT pg_advisory_unlock(%s)", (pa.LOCK_KEY,))


def test_failure_is_recorded_per_stock_with_tr_id(pool, clean_tables, redis_client, settings, monkeypatch):
    with pool.connection() as conn:
        seed(conn)
        monkeypatch.setattr(pa, "process", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
        run(conn, redis_client, settings)
        rows = conn.execute("SELECT target_key, tr_id FROM collection_failure").fetchall()
        conn.execute("TRUNCATE collection_failure, collection_run RESTART IDENTITY CASCADE")
        conn.commit()
    assert rows == [("005930", "calc.price_adjusted")]                 # tr_id가 있어야 재수집이 종목만 다시 넣는다
