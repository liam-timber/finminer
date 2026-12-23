"""수정주가 계수 추출 (LS t8410 sujung=Y + daily_price → price_adjustment_event, #20).

수정주가 = 원주가 × (그 날보다 뒤에 있는 이벤트 ratio의 곱). 이 모듈은 이벤트(날짜, ratio)만 만든다.
계산은 API가 읽을 때 한다 (docs/erd/erd.dbml price_adjustment_event).

이벤트 두 종류
- LS_RATE: 원주가 행(daily_price)의 ls_rate가 0이 아닌 날. ratio = 1 + rate/100 (정확).
  실측: 005930 2018-05-04 rate -98.00 → ×0.02, 000050 이벤트 7개 모두 LS 수정주가 변화와 일치.
- LS_ADJ_INFERRED: rate 표시 없이 LS 수정주가에만 반영된 이벤트 (실측 035720 2000-02-03 ×2.0, 2017-07-10 ×0.996).
  날마다 f = 수정 종가 / 원 종가. f는 이벤트 사이에서 일정하고, LS 수정주가는 정수 반올림이라
  f는 [(수정-1)/원, (수정+1)/원] 구간 안에 있다. 구간들이 계속 겹치는 동안 같은 구간(segment)으로 묶고,
  겹치지 않는 날에 새 구간을 시작한다 → 그날이 이벤트, ratio = 앞 구간 f / 뒤 구간 f.
  한 날만 튀었다가 돌아오는 구간(앞뒤 구간이 서로 겹침)은 자료 오류로 보고 버린다.

검증: 받은 구간 안에서 원주가 × 이벤트 ratio로 다시 만든 수정 종가가 LS 수정 종가와 1원 넘게 다르면
종목마다 한 줄로 경고한다 (event=adjust_mismatch). 이것이 #20 검증 리포트의 원자료다.

저장 규칙 (멱등)
- 같은 (종목, 날짜)는 upsert. LS_RATE는 항상 덮어쓰고, 추정은 오차(ratio_error)가 더 작을 때만 덮어쓴다
  (매일 수집은 14일 구간이라 구간 끝 이벤트 추정이 거칠다. 백필의 정밀한 값을 망치지 않게).
- 전체 기간 수집(from <= 1985-01-04)이면 그 종목 이벤트를 지우고 다시 만든다 (사라진 추정 정리).

작업: ls.price_adjustment
  params: ls.daily_price와 같다 ({"stock_codes": [...], "from", "to"} 또는 target_date + lookback_days).
  원주가는 DB에서 읽으므로 ls.daily_price가 먼저 저장한 날만 쓴다 (없는 날은 다음 수집 구간이 메운다).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import psycopg

from . import daily_price  # 모듈로 가져온다: daily_price → jobs → 이 모듈 순서로 import될 때 순환을 피함
from .db import stock_periods
from .jobqueue import JobContext, JobResult
from .jobparams import resolve_range
from .jobs import register
from .sources.ls import LsClient

log = logging.getLogger(__name__)

JOB_TYPE = "ls.price_adjustment"
TR_CD = "t8410"
SOURCE = "LS"
METHOD_RATE = "LS_RATE"
METHOD_INFERRED = "LS_ADJ_INFERRED"
ROUNDING_WON = 1.0         # LS 수정주가 반올림 허용 범위 (원). 반올림·버림 어느 쪽이든 1원 안
MISMATCH_TOLERANCE = 1.0   # 검증: 다시 만든 수정 종가와 LS 수정 종가 차이 허용 (원)
MISMATCH_EXAMPLES = 3
RATIO_PLACES = Decimal("1e-10")  # NUMERIC(20,10)


@dataclass(frozen=True)
class Day:
    trade_date: date
    raw_close: int
    adj_close: int

    @property
    def low(self) -> float:
        return max(self.adj_close - ROUNDING_WON, 0.0) / self.raw_close

    @property
    def high(self) -> float:
        return (self.adj_close + ROUNDING_WON) / self.raw_close


@dataclass(frozen=True)
class Segment:
    """f(수정/원)가 일정한 연속 구간. low~high = 구간 안 모든 날 허용 범위의 교집합."""
    start: date
    end: date
    low: float
    high: float
    days: int

    @property
    def mid(self) -> float:
        return (self.low + self.high) / 2

    @property
    def rel_half(self) -> float:
        return (self.high - self.low) / 2 / self.mid if self.mid > 0 else float("inf")

    def overlaps(self, other: Segment) -> bool:
        return max(self.low, other.low) <= min(self.high, other.high)

    def merge(self, other: Segment) -> Segment:
        return Segment(min(self.start, other.start), max(self.end, other.end), max(self.low, other.low),
                       min(self.high, other.high), self.days + other.days)


@dataclass(frozen=True)
class Event:
    event_date: date
    ratio: Decimal
    ratio_error: Decimal
    method: str
    ls_jongchk: int | None = None
    ls_rate: Decimal | None = None


def segments(days: Sequence[Day]) -> list[Segment]:
    """날짜 오름차순 days를 f가 일정한 구간으로 나눈다. 한 날만 튀는 구간은 버리고 앞뒤를 합친다."""
    result: list[Segment] = []
    for d in days:
        seg = Segment(d.trade_date, d.trade_date, d.low, d.high, 1)
        if result and result[-1].overlaps(seg):
            result[-1] = result[-1].merge(seg)
        else:
            result.append(seg)
    return _drop_spikes(result)


def _drop_spikes(segs: list[Segment]) -> list[Segment]:
    changed = True
    while changed:
        changed = False
        for i in range(1, len(segs) - 1):
            if segs[i].days == 1 and segs[i - 1].overlaps(segs[i + 1]):
                log.debug("수정 비율이 하루만 튐 %s (자료 오류로 보고 제외)", segs[i].start)
                segs = segs[: i - 1] + [segs[i - 1].merge(segs[i + 1])] + segs[i + 2:]
                changed = True
                break
    return segs


def inferred_events(segs: Sequence[Segment]) -> list[Event]:
    """구간 경계마다 이벤트. ratio = 앞 구간 f / 뒤 구간 f, 오차 = 두 구간 상대 반폭의 합."""
    events = []
    for before, after in zip(segs, segs[1:]):
        if before.mid <= 0 or after.mid <= 0:
            continue
        ratio = before.mid / after.mid
        error = before.rel_half + after.rel_half
        events.append(Event(after.start, _dec(ratio), _dec(min(error, 1e9)), METHOD_INFERRED))
    return events


def rate_event(trade_date: date, jongchk: int | None, rate: Decimal | None) -> Event | None:
    if rate is None or rate == 0 or rate <= -100:
        return None
    return Event(trade_date, (1 + rate / 100).quantize(RATIO_PLACES), Decimal(0), METHOD_RATE, jongchk, rate)


def combine(rate_events: Sequence[Event], inferred: Sequence[Event], stock_code: str) -> list[Event]:
    """같은 날이면 LS_RATE를 쓴다. 두 값이 오차 범위 밖으로 다르면 경고."""
    by_date = {e.event_date: e for e in rate_events}
    for e in inferred:
        rated = by_date.get(e.event_date)
        if rated is None:
            by_date[e.event_date] = e
            continue
        diff = abs(float(e.ratio) / float(rated.ratio) - 1)
        if diff > float(e.ratio_error) + 1e-9:
            log.warning("t8410 %s %s: rate 비율 %s와 수정주가 추정 %s가 다름 (rate 사용)", stock_code, e.event_date,
                        rated.ratio, e.ratio, extra={"event": "adjust_rate_mismatch", "tr_cd": TR_CD,
                                                     "stock_code": stock_code, "first_date": e.event_date.isoformat()})
    return [by_date[d] for d in sorted(by_date)]


def mismatches(days: Sequence[Day], events: Sequence[Event], f_end: float) -> list[tuple[Day, float]]:
    """원주가 × (그 날보다 뒤, 구간 안 이벤트 ratio의 곱) × 마지막 구간 f 와 LS 수정 종가 비교."""
    found = []
    ordered = sorted(events, key=lambda e: e.event_date)
    factor = f_end
    j = len(ordered) - 1
    for d in reversed(days):
        while j >= 0 and ordered[j].event_date > d.trade_date:
            factor *= float(ordered[j].ratio)
            j -= 1
        diff = d.raw_close * factor - d.adj_close
        if abs(diff) > MISMATCH_TOLERANCE + 1e-9:
            found.append((d, diff))
    found.reverse()
    return found


def _dec(x: float) -> Decimal:
    return Decimal(repr(x)).quantize(RATIO_PLACES)


# ── DB ─────────────────────────────────────────────────

@dataclass(frozen=True)
class RawRow:
    stock_id: int
    trade_date: date
    close_price: int
    ls_jongchk: int | None
    ls_rate: Decimal | None


def load_raw(conn: psycopg.Connection, stock_ids: Sequence[int], start: date, end: date) -> list[RawRow]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT stock_id, trade_date, close_price, ls_jongchk, ls_rate FROM daily_price
            WHERE stock_id = ANY(%(ids)s) AND trade_date BETWEEN %(s)s AND %(e)s
            ORDER BY stock_id, trade_date
            """,
            {"ids": list(stock_ids), "s": start, "e": end},
        )
        return [RawRow(*r) for r in cur.fetchall()]


UPSERT_SQL = """
INSERT INTO price_adjustment_event (stock_id, event_date, ratio, ratio_error, method, ls_jongchk, ls_rate, source)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (stock_id, event_date) DO UPDATE SET
    ratio = EXCLUDED.ratio, ratio_error = EXCLUDED.ratio_error, method = EXCLUDED.method,
    ls_jongchk = EXCLUDED.ls_jongchk, ls_rate = EXCLUDED.ls_rate, source = EXCLUDED.source
WHERE EXCLUDED.method = 'LS_RATE'
   OR (price_adjustment_event.method <> 'LS_RATE' AND EXCLUDED.ratio_error <= price_adjustment_event.ratio_error)
"""


def save_events(conn: psycopg.Connection, stock_id: int, events: Sequence[Event], *, replace: bool) -> int:
    with conn.cursor() as cur:
        if replace:
            cur.execute("DELETE FROM price_adjustment_event WHERE stock_id = %s", (stock_id,))
        if events:
            cur.executemany(UPSERT_SQL, [
                (stock_id, e.event_date, e.ratio, e.ratio_error, e.method, e.ls_jongchk, e.ls_rate, SOURCE)
                for e in events])
    return len(events)


# ── 종목 하나 ───────────────────────────────────────────

@dataclass(frozen=True)
class StockSummary:
    rate_events: int
    inferred_events: int
    mismatch_count: int


def process(conn: psycopg.Connection, client: LsClient, stock_code: str, start: date, end: date,
            *, full_history: bool) -> StockSummary:
    adjusted = {b.trade_date: b.close_price for b in daily_price.fetch_range(client, stock_code, start, end, sujung="Y")}
    periods = stock_periods(conn, stock_code)
    raw_rows = load_raw(conn, [p.id for p in periods], start, end)

    by_stock: dict[int, list[RawRow]] = {}
    for r in raw_rows:
        by_stock.setdefault(r.stock_id, []).append(r)

    rate_total = inferred_total = mismatch_total = 0
    for stock_id, rows in by_stock.items():
        rates = [e for r in rows if (e := rate_event(r.trade_date, r.ls_jongchk, r.ls_rate))]
        days = [Day(r.trade_date, r.close_price, adjusted[r.trade_date])
                for r in rows if r.trade_date in adjusted and r.close_price > 0 and adjusted[r.trade_date] > 0]
        segs = segments(days)
        events = combine(rates, inferred_events(segs), stock_code)
        save_events(conn, stock_id, events, replace=full_history)

        rate_total += sum(e.method == METHOD_RATE for e in events)
        inferred_total += sum(e.method == METHOD_INFERRED for e in events)
        if segs:
            bad = mismatches(days, events, segs[-1].mid)
            mismatch_total += len(bad)
            _log_mismatches(stock_code, bad)
    return StockSummary(rate_total, inferred_total, mismatch_total)


def _log_mismatches(stock_code: str, bad: Sequence[tuple[Day, float]]) -> None:
    if not bad:
        return
    worst = max(abs(diff) for _, diff in bad)
    examples = "; ".join(f"{d.trade_date} 원{d.raw_close} LS수정{d.adj_close} 차이{diff:+.1f}" for d, diff in bad[:MISMATCH_EXAMPLES])
    log.warning("t8410 %s: 다시 만든 수정 종가가 LS와 %d일 다름 (최대 %.1f원). 예: %s", stock_code, len(bad), worst,
                examples, extra={"event": "adjust_mismatch", "tr_cd": TR_CD, "stock_code": stock_code,
                                 "count": len(bad), "max_diff": round(worst, 1),
                                 "first_date": bad[0][0].trade_date.isoformat(),
                                 "last_date": bad[-1][0].trade_date.isoformat()})


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], LsClient] = lambda ctx: LsClient(ctx.redis, ctx.settings)  # noqa: E731


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    start, end = resolve_range(params, ctx.job.target_date_value, JOB_TYPE)
    full_history = start <= daily_price.LS_HISTORY_START

    codes: list[str] = params.get("stock_codes") or daily_price._active_codes(ctx.conn, end)
    client = client_factory(ctx)
    success = rate_total = inferred_total = mismatch_total = 0
    try:
        for code in codes:
            try:
                summary = process(ctx.conn, client, code, start, end, full_history=full_history)
                rate_total += summary.rate_events
                inferred_total += summary.inferred_events
                mismatch_total += summary.mismatch_count
                ctx.resolve(code)
                success += 1
            except Exception as e:  # noqa: BLE001 - 종목 하나 실패는 기록하고 다음 종목으로
                log.warning("t8410(수정) 실패 %s: %s", code, e, extra={
                    "event": "target_failed", "tr_cd": TR_CD, "stock_code": code, "error_code": type(e).__name__})
                ctx.record_failure(code, tr_id=TR_CD, error_code=type(e).__name__, error_message=str(e))
    finally:
        client.close()
    log.info("수정 계수: rate %d개, 추정 %d개, LS와 다른 날 %d일 (%s~%s, 종목 %d개)", rate_total, inferred_total,
             mismatch_total, start, end, len(codes), extra={
                 "event": "adjust_summary", "rate_events": rate_total, "inferred_events": inferred_total,
                 "mismatch_count": mismatch_total, "first_date": start.isoformat(), "last_date": end.isoformat()})
    return JobResult(total_count=len(codes), success_count=success)
