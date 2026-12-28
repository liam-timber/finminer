"""거래일 달력 (#12): 과거는 일봉 날짜, 미래는 주말·고정 휴장일(#145)만 뺀 예상, 다음·이전 거래일, 멱등."""

from datetime import date

import pytest

from finminer_collector import trading_calendar as tc
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.runs import start_run


def _started(conn, run_id):
    """워커처럼 실행 기록(RUNNING)을 먼저 커밋한다 (#133: 대상마다 커밋·실패 대상 롤백이 이 행을 지우지 않게)."""
    conn.commit()
    return run_id


def test_build_past_from_prices_and_future_weekdays():
    # 2026-12-24(목) 거래, 12-25(금) 성탄절 휴장, 12-26(토) 주말 / 일봉 마지막 날 12-24
    open_days = {date(2026, 12, 23), date(2026, 12, 24)}
    days = {d.trade_date: d for d in tc.build(open_days, date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 29))}
    assert days[date(2026, 12, 24)] == tc.Day(date(2026, 12, 24), True, None)
    assert days[date(2026, 12, 25)] == tc.Day(date(2026, 12, 25), True, "예상")        # 공휴일 미반영 (예상)
    assert days[date(2026, 12, 26)] == tc.Day(date(2026, 12, 26), False, "예상·주말")
    assert days[date(2026, 12, 28)].is_open and days[date(2026, 12, 28)].note == "예상"


def test_build_future_marks_fixed_krx_holidays():
    # 일봉 마지막 날 2026-12-24 → 2026-12-31(목) 연말 휴장, 2027-01-01(금) 신정은 예상 휴장 (#145)
    # 2027-12-31은 금요일이라 그날, 2028-12-31(일)이면 12-29(금)가 연말 휴장
    days = {d.trade_date: d for d in tc.build({date(2026, 12, 24)}, date(2026, 12, 24), date(2026, 12, 24),
                                              date(2029, 1, 2))}
    assert days[date(2026, 12, 30)] == tc.Day(date(2026, 12, 30), True, "예상")
    assert days[date(2026, 12, 31)] == tc.Day(date(2026, 12, 31), False, "예상·연말휴장")
    assert days[date(2027, 1, 1)] == tc.Day(date(2027, 1, 1), False, "예상·신정")
    assert not days[date(2027, 12, 31)].is_open
    assert days[date(2028, 12, 29)] == tc.Day(date(2028, 12, 29), False, "예상·연말휴장")
    assert days[date(2028, 12, 28)].is_open and days[date(2028, 12, 31)].note == "예상·주말"
    assert days[date(2029, 1, 1)] == tc.Day(date(2029, 1, 1), False, "예상·신정")


def test_fixed_holiday_is_only_for_the_future():
    # 과거는 일봉이 있으면 거래일 (예: 연말 휴장이 없던 해에 12/31 거래가 있었다면 그대로)
    days = {d.trade_date: d for d in tc.build({date(1998, 12, 31)}, date(1998, 12, 31), date(1998, 12, 31),
                                              date(1998, 12, 31))}
    assert days[date(1998, 12, 31)].is_open


def test_build_marks_weekday_without_prices_as_closed_and_saturday_session_open():
    # 1999-01-02(토) 토요일 장 거래, 1999-01-01(금) 신정 휴장
    open_days = {date(1998, 12, 31), date(1999, 1, 2), date(1999, 1, 4)}
    days = {d.trade_date: d for d in tc.build(open_days, date(1998, 12, 31), date(1999, 1, 4), date(1999, 1, 4))}
    assert days[date(1999, 1, 1)] == tc.Day(date(1999, 1, 1), False, "휴장")
    assert days[date(1999, 1, 2)].is_open                              # 토요일이지만 일봉이 있으니 거래일
    assert days[date(1999, 1, 3)] == tc.Day(date(1999, 1, 3), False, "주말")


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE daily_price, stock, company RESTART IDENTITY CASCADE")


def test_handler_builds_calendar_and_next_previous_trading_day(pool, clean_tables, redis_client, settings):
    assert HANDLERS[tc.JOB_TYPE] is tc.handle
    with pool.connection() as conn:
        sid = conn.execute("""INSERT INTO stock (stock_code, isin, name, market, stock_type, source)
                              VALUES ('005930', 'KR7005930003', '삼성전자', 'KOSPI', 'COMMON', 'LS') RETURNING id""").fetchone()[0]
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO daily_price (stock_id, trade_date, close_price, source) VALUES (%s, %s, 100, 'LS')",
                            [(sid, d) for d in (date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24))])
        params = {"lookback_days": 14, "until": "2027-01-08"}   # 일봉 뒤 이어진 작업처럼 다른 params가 섞여도 됨
        job = Job(type=tc.JOB_TYPE, params=params, target_date="2026-12-24")
        ctx = JobContext(conn, _started(conn, start_run(conn, job.type, None, job.params)), job, redis_client, settings)
        result = tc.handle(ctx, params)
        again = tc.handle(ctx, params)
        rows = conn.execute("SELECT count(*), count(*) FILTER (WHERE is_open) FROM trading_calendar").fetchone()

        assert tc.next_trading_day(conn, date(2026, 12, 22)) == date(2026, 12, 23)
        assert tc.next_trading_day(conn, date(2026, 12, 24)) == date(2026, 12, 25)   # 미래는 예상값 (공휴일 미반영)
        assert tc.previous_trading_day(conn, date(2026, 12, 23)) == date(2026, 12, 22)
        assert tc.next_trading_day(conn, date(2030, 1, 1)) is None                   # 달력 밖
    assert result.total_count == 18 and again.total_count == 18                       # 12/22 ~ 1/8
    assert rows == (18, 3 + 9)       # 실제 3일 + 예상 평일 11일(12/25~1/8) 중 연말 휴장 12/31·신정 1/1 제외 (#145)
