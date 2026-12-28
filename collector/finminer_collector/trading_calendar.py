"""거래일 달력 (#12). 외부 호출 없이 DB만으로 만든다.

- 과거(일봉 첫날 ~ 일봉 마지막 날): 그날 일봉(daily_price)이 한 종목이라도 있으면 거래일, 없으면 휴장.
  LS 일봉은 1985-01-04부터 있다. 토요일 장(2000년까지)도 일봉이 있으면 그대로 거래일이 된다.
- 미래(일봉 마지막 날 다음 ~ until, 기본 내년 말): 주말과 **매년 고정인 KRX 휴장일**만 휴장으로 보는 **예상값**
  (note='예상…'). 고정 휴장일은 신정(1/1)과 연말 휴장(12월 마지막 평일, 12/31이 주말이면 그 전 평일) (#145:
  배당락일 계산에 필요). 그 밖의 공휴일은 아직 반영하지 않는다 (사용자 결정, 휴장일 출처는 나중에).
  실제 거래 여부는 그날 일봉이 들어오면 다음 실행에서 과거 쪽 규칙으로 바로잡힌다.
- 매번 전체를 다시 계산해 upsert한다 (약 1만 5천 행, 멱등). 일봉 수집이 끝나면 이어서 돈다 (crontab의 then).

주의: 어떤 거래일의 일봉 수집이 통째로 실패하면 그날이 휴장으로 보일 수 있다.
매일 수집이 최근 14일을 다시 받으므로 다음 날 수집 뒤 바로잡힌다.

작업: calc.trading_calendar
  params: {"until": "YYYY-MM-DD"} (없으면 내년 12/31). 일봉에서 이어진 경우 함께 오는 lookback_days 등은 무시한다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import psycopg

from .jobqueue import JobContext, JobResult
from .jobs import register

log = logging.getLogger(__name__)

JOB_TYPE = "calc.trading_calendar"
NOTE_WEEKEND = "주말"
NOTE_CLOSED = "휴장"
NOTE_ESTIMATED = "예상"   # 미래: 주말·고정 휴장일만 뺀 값 (공휴일 미반영)
NOTE_NEW_YEAR = "신정"
NOTE_YEAR_END = "연말휴장"


def fixed_holiday(d: date) -> str | None:
    """매년 고정인 KRX 휴장일 (#145). 신정, 연말 휴장(12월 마지막 평일). 주말이면 None (주말로 표시)."""
    if d.weekday() >= 5:
        return None
    if d.month == 1 and d.day == 1:
        return NOTE_NEW_YEAR
    if d.month == 12 and all((d + timedelta(days=k)).weekday() >= 5 for k in range(1, 32 - d.day)):
        return NOTE_YEAR_END
    return None


@dataclass(frozen=True)
class Day:
    trade_date: date
    is_open: bool
    note: str | None


def build(open_days: set[date], first: date, last: date, until: date) -> list[Day]:
    """first~last는 실제(일봉 기준), last 다음~until은 예상."""
    days = []
    d = first
    while d <= until:
        weekend = d.weekday() >= 5
        if d <= last:
            is_open = d in open_days
            note = None if is_open else (NOTE_WEEKEND if weekend else NOTE_CLOSED)
        else:
            holiday = fixed_holiday(d)
            is_open = not weekend and holiday is None
            note = f"{NOTE_ESTIMATED}·{NOTE_WEEKEND if weekend else holiday}" if not is_open else NOTE_ESTIMATED
        days.append(Day(d, is_open, note))
        d += timedelta(days=1)
    return days


def save(conn: psycopg.Connection, days: list[Day]) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO trading_calendar (trade_date, is_open, note)
            SELECT * FROM unnest(%s::date[], %s::boolean[], %s::varchar[])
            ON CONFLICT (trade_date) DO UPDATE SET is_open = EXCLUDED.is_open, note = EXCLUDED.note
            WHERE (trading_calendar.is_open, trading_calendar.note) IS DISTINCT FROM (EXCLUDED.is_open, EXCLUDED.note)
            """,
            ([d.trade_date for d in days], [d.is_open for d in days], [d.note for d in days]),
        )
        return cur.rowcount


def next_trading_day(conn: psycopg.Connection, d: date) -> date | None:
    """d 다음(d 제외) 거래일. 공시 available_date(접수 다음 거래일)에 쓴다. 달력 밖이면 None."""
    row = conn.execute("SELECT min(trade_date) FROM trading_calendar WHERE is_open AND trade_date > %s",
                       (d,)).fetchone()
    return row[0] if row else None


def previous_trading_day(conn: psycopg.Connection, d: date) -> date | None:
    """d 이전(d 제외) 거래일. 배당락일(기준일 직전 거래일)에 쓴다."""
    row = conn.execute("SELECT max(trade_date) FROM trading_calendar WHERE is_open AND trade_date < %s",
                       (d,)).fetchone()
    return row[0] if row else None


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    with ctx.conn.cursor() as cur:
        cur.execute("SELECT DISTINCT trade_date FROM daily_price")
        open_days = {r[0] for r in cur.fetchall()}
    if not open_days:
        raise RuntimeError(f"{JOB_TYPE}: daily_price가 비어 있어 달력을 만들 수 없습니다 (일봉 백필 먼저)")
    first, last = min(open_days), max(open_days)
    until = date.fromisoformat(params["until"]) if params.get("until") else date(last.year + 1, 12, 31)
    if until < last:
        until = last
    days = build(open_days, first, last, until)
    changed = save(ctx.conn, days)
    confirmed_open = sum(d.is_open for d in days if d.trade_date <= last)
    log.info("거래일 달력: %s~%s 실제 거래일 %d일, %s~%s 예상(주말·신정·연말 휴장 제외), 바뀐 행 %d",
             first, last, confirmed_open, last + timedelta(days=1), until, changed, extra={
                 "event": "calendar_summary", "first_date": first.isoformat(), "last_date": until.isoformat(),
                 "count": changed, "total_count": len(days)})
    return JobResult(total_count=len(days), success_count=len(days))
