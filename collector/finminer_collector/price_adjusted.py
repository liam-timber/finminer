"""수정주가·총수익 지수 (#159). daily_price + price_adjustment_event + dividend → daily_price_adjusted.

계산은 여기 한 곳이다 (API·백테스트는 이 테이블을 읽는다).

- adjust_factor(d) = d보다 뒤에 있는 수정 이벤트 ratio의 곱 (최신일 = 1). 수정 OHLC = 원주가 × factor,
  수정 거래량 = 원 거래량 ÷ factor. 이벤트는 "그 날보다 앞선 가격에 ratio를 곱한다" (#20과 같은 정의).
- daily_return(t) = (종가_t + 현금배당_t) ÷ (종가_t-1 × 수정비율_t) − 1
  - 수정비율_t: 전 거래일 다음 ~ t 사이 이벤트 ratio의 곱 (보통 t 하루)
  - 현금배당_t: 전 거래일 다음 ~ t 사이에 배당락일이 있는 현금배당 합 (원/주, 그날 주식 기준)
  - 주식배당은 수정 계수(기준가)에 이미 있어 넣지 않는다 (이중 계산 방지)
- total_return_index: 첫 거래일 = 1, 날마다 (1 + daily_return)을 곱한다 (현금배당 재투자).
  수익률·지수 모두 날마다 저장 자릿수(소수 12자리)로 반올림해 이어 곱한다 (증분 = 전체가 정확히 같게, 오차 무시 수준)

증분 (price_adjusted_state): 종목마다 입력 지문을 저장한다. 지문이 같으면 최근 RECENT_DAYS일만 다시 계산하고
(일봉은 매일 최근 14일을 다시 받는다), 다르면 그 종목 전체.
지문은 **최근 구간보다 앞(기준 시점 = 마지막 계산일 − RECENT_DAYS)의 입력**만으로 만든다 (#171). 최근 구간은 어차피
매일 다시 계산하므로, 새 날이 붙거나 최근 배당이 생긴 것만으로는 전체를 다시 하지 않는다.
- 수정 이벤트: 전부 (새 이벤트는 과거 전체의 수정 계수를 바꾼다)
- 현금배당: 기준 시점 앞의 배당락만 / 일봉: 기준 시점 앞의 행 수·첫날·종가 합 (옛 구간 재수집·백필)
수정 이벤트는 매일 최근 구간을 지우고 다시 넣어서 시각(created_at)으로는 변경을 알 수 없다.

계산 시작일 (#170): 수정 이벤트에 SERIES_BREAK(LS 비율이 실제 주가와 맞지 않는 날, ratio 1)가 있으면 마지막 SERIES_BREAK
날부터 만든다 (그날 지수 = 1). 그 앞은 틀린 비율이 섞여 있어 원주가만 둔다. 시작일이 생기거나 바뀌면 이벤트가 바뀌어
지문이 달라지므로 그 종목 전체를 다시 계산한다.

데이터 주의: 2001년 이전은 금액 없는 현금배당이 빠져 지수가 실제보다 낮다 (배당 2단계 전).
수정주가는 오늘 기준이라 과거 시점에 몰랐던 이벤트가 들어 있다.

작업: calc.price_adjusted
  params: {"stock_codes": [...]} (없으면 전 종목), {"full": true} (지문과 상관없이 전체 다시)
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

import psycopg

from .jobqueue import DeferJob, JobContext, JobResult
from .jobs import register

log = logging.getLogger(__name__)

JOB_TYPE = "calc.price_adjusted"
METHOD_BREAK = "SERIES_BREAK"   # price_adjustment.METHOD_BREAK (그 모듈은 LS 클라이언트를 가져와 여기서 import하지 않는다)
RECENT_DAYS = 45          # 증분 때 다시 계산하는 최근 구간 (일봉 재수집 14일보다 넉넉히)
PREC = 40
Q_FACTOR, Q_PRICE, Q_RETURN, Q_INDEX = Decimal("1e-10"), Decimal("1e-4"), Decimal("1e-12"), Decimal("1e-12")
ONE = Decimal(1)


@dataclass(frozen=True)
class Price:
    trade_date: date
    open: int | None
    high: int | None
    low: int | None
    close: int
    volume: int | None


@dataclass(frozen=True)
class Row:
    trade_date: date
    adjust_factor: Decimal
    adj_open: Decimal | None
    adj_high: Decimal | None
    adj_low: Decimal | None
    adj_close: Decimal
    adj_volume: int | None
    cash_dividend: Decimal | None
    daily_return: Decimal | None
    total_return_index: Decimal


def compute(prices: Sequence[Price], events: Sequence[tuple[date, Decimal]], dividends: Sequence[tuple[date, Decimal]],
            *, anchor: tuple[date, int, Decimal] | None = None) -> list[Row]:
    """prices(날짜 오름차순)의 수정주가·총수익 지수.

    anchor: 증분 계산의 시작점 (그 전 거래일, 그날 원 종가, 그날 저장된 지수). prices는 anchor 다음 날부터.
    없으면 prices 첫날 지수 = 1.
    """
    with localcontext() as ctx:
        ctx.prec = PREC
        ordered = sorted(events)
        # 날짜별 factor: 뒤에서부터 이벤트를 곱해 간다
        factors: list[Decimal] = [ONE] * len(prices)
        factor, nxt = ONE, len(ordered) - 1
        for i in range(len(prices) - 1, -1, -1):
            while nxt >= 0 and ordered[nxt][0] > prices[i].trade_date:
                factor *= ordered[nxt][1]
                nxt -= 1
            factors[i] = factor

        out: list[Row] = []
        prev_date, prev_close, index = (anchor[0], anchor[1], anchor[2]) if anchor else (None, None, ONE)
        divs = sorted(dividends)
        # 포인터: 이벤트·배당을 날짜 순으로 한 번만 지나간다 (anchor 이전 것은 건너뜀)
        ei = next((k for k, (d, _) in enumerate(ordered) if prev_date is None or d > prev_date), len(ordered))
        di = next((k for k, (d, _) in enumerate(divs) if prev_date is None or d > prev_date), len(divs))
        for i, p in enumerate(prices):
            f = factors[i]
            ratio, dividend = ONE, Decimal(0)
            while ei < len(ordered) and ordered[ei][0] <= p.trade_date:
                ratio *= ordered[ei][1]
                ei += 1
            while di < len(divs) and divs[di][0] <= p.trade_date:
                dividend += divs[di][1]
                di += 1
            if prev_date is None:      # 첫날(anchor 없음): 그 전 배당은 반영할 가격이 없다
                dividend = Decimal(0)
            ret = None
            if prev_close:   # 첫날이나 전일 종가 0이면 수익률 없음, 지수 그대로
                ret = ((Decimal(p.close) + dividend) / (Decimal(prev_close) * ratio) - ONE).quantize(Q_RETURN, ROUND_HALF_UP)
                # 날마다 저장 자릿수로 반올림해 이어 곱한다: 증분 계산(저장된 지수에서 시작)과 전체 계산이 정확히 같게
                index = (index * (ONE + ret)).quantize(Q_INDEX, ROUND_HALF_UP)

            def adj(v: int | None) -> Decimal | None:
                return None if v is None else (Decimal(v) * f).quantize(Q_PRICE, ROUND_HALF_UP)

            out.append(Row(
                trade_date=p.trade_date, adjust_factor=f.quantize(Q_FACTOR, ROUND_HALF_UP),
                adj_open=adj(p.open), adj_high=adj(p.high), adj_low=adj(p.low), adj_close=adj(p.close),
                adj_volume=None if p.volume is None else int((Decimal(p.volume) / f).quantize(ONE, ROUND_HALF_UP)),
                cash_dividend=dividend if dividend else None,
                daily_return=ret,
                total_return_index=index.quantize(Q_INDEX, ROUND_HALF_UP),
            ))
            prev_date, prev_close = p.trade_date, p.close
        return out


# ── DB ─────────────────────────────────────────────────

def load_prices(conn: psycopg.Connection, stock_id: int, since: date | None = None) -> list[Price]:
    rows = conn.execute(
        """SELECT trade_date, open_price, high_price, low_price, close_price, volume FROM daily_price
           WHERE stock_id = %s AND (%s::date IS NULL OR trade_date >= %s) ORDER BY trade_date""",
        (stock_id, since, since)).fetchall()
    return [Price(*r) for r in rows]


def load_inputs(conn: psycopg.Connection, stock_id: int) -> tuple[list[tuple[date, Decimal]], list[tuple[date, Decimal]]]:
    """(수정 이벤트, 현금배당(배당락일·금액))."""
    events = [(d, r) for d, r in conn.execute(
        "SELECT event_date, ratio FROM price_adjustment_event WHERE stock_id = %s ORDER BY event_date",
        (stock_id,)).fetchall()]
    dividends = [(d, a) for d, a in conn.execute(
        """SELECT ex_dividend_date, dividend_per_share FROM dividend
           WHERE stock_id = %s AND dividend_type = 'CASH' AND ex_dividend_date IS NOT NULL
           ORDER BY ex_dividend_date, record_date""", (stock_id,)).fetchall()]
    return events, dividends


def series_start(conn: psycopg.Connection, stock_id: int) -> date | None:
    """마지막 SERIES_BREAK 날 (#170). 없으면 None (첫 거래일부터)."""
    return conn.execute("SELECT max(event_date) FROM price_adjustment_event WHERE stock_id = %s AND method = %s",
                        (stock_id, METHOD_BREAK)).fetchone()[0]


def fingerprint(conn: psycopg.Connection, stock_id: int, events: Sequence[tuple[date, Decimal]],
                dividends: Sequence[tuple[date, Decimal]], cutoff: date) -> str:
    """기준 시점(cutoff) 앞의 입력 지문 (#171). 수정 이벤트는 전부, 배당·일봉은 cutoff 앞만."""
    count, first, close_sum = conn.execute(
        "SELECT count(*), min(trade_date), sum(close_price) FROM daily_price WHERE stock_id = %s AND trade_date < %s",
        (stock_id, cutoff)).fetchone()
    text = "|".join([
        ",".join(f"{d}:{r.normalize()}" for d, r in events),
        ",".join(f"{d}:{a.normalize()}" for d, a in dividends if d < cutoff),
        f"{count}:{first}:{close_sum}",
    ])
    return hashlib.sha256(text.encode()).hexdigest()


COLUMNS = ["trade_date", "adjust_factor", "adj_open", "adj_high", "adj_low", "adj_close", "adj_volume",
           "cash_dividend", "daily_return", "total_return_index"]


def save(conn: psycopg.Connection, stock_id: int, rows: Sequence[Row], since: date | None,
         input_hash: str) -> None:
    """since 이후(없으면 그 종목 전체) 행을 지우고 rows를 넣는다. 상태(지문)도 갱신."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM daily_price_adjusted WHERE stock_id = %s AND (%s::date IS NULL OR trade_date >= %s)",
                    (stock_id, since, since))
        if rows:
            cur.execute(
                f"""INSERT INTO daily_price_adjusted (stock_id, {", ".join(COLUMNS)})
                    SELECT %s, * FROM unnest(%s::date[], %s::numeric[], %s::numeric[], %s::numeric[], %s::numeric[],
                                             %s::numeric[], %s::bigint[], %s::numeric[], %s::numeric[], %s::numeric[])""",
                (stock_id, *([getattr(r, c) for r in rows] for c in COLUMNS)))
        last = rows[-1].trade_date if rows else since
        if last is not None:
            cur.execute(
                """INSERT INTO price_adjusted_state (stock_id, input_hash, last_trade_date) VALUES (%s, %s, %s)
                   ON CONFLICT (stock_id) DO UPDATE SET input_hash = EXCLUDED.input_hash,
                       last_trade_date = EXCLUDED.last_trade_date, calculated_at = now()""",
                (stock_id, input_hash, last))


def process(conn: psycopg.Connection, stock_id: int, *, full: bool = False) -> tuple[str, int]:
    """종목 하나. (방식 'full'·'recent'·'empty', 쓴 행 수)."""
    events, dividends = load_inputs(conn, stock_id)
    state = conn.execute("SELECT input_hash, last_trade_date FROM price_adjusted_state WHERE stock_id = %s",
                         (stock_id,)).fetchone()
    restart = state[1] - timedelta(days=RECENT_DAYS) if state else None
    if not full and state and state[0] == fingerprint(conn, stock_id, events, dividends, restart):
        anchor = conn.execute(
            """SELECT a.trade_date, p.close_price, a.total_return_index FROM daily_price_adjusted a
               JOIN daily_price p ON p.stock_id = a.stock_id AND p.trade_date = a.trade_date
               WHERE a.stock_id = %s AND a.trade_date < %s ORDER BY a.trade_date DESC LIMIT 1""",
            (stock_id, restart)).fetchone()
        if anchor:
            prices = load_prices(conn, stock_id, anchor[0] + timedelta(days=1))
            rows = compute(prices, events, dividends, anchor=(anchor[0], anchor[1], anchor[2]))
            last = rows[-1].trade_date if rows else state[1]
            save(conn, stock_id, rows, anchor[0] + timedelta(days=1),
                 fingerprint(conn, stock_id, events, dividends, last - timedelta(days=RECENT_DAYS)))
            return "recent", len(rows)
    prices = load_prices(conn, stock_id, series_start(conn, stock_id))
    if not prices:
        save(conn, stock_id, [], None, "")   # 시작일 뒤 일봉이 없으면 남은 행도 지운다 (상태는 갱신 안 함)
        return "empty", 0
    rows = compute(prices, events, dividends)
    save(conn, stock_id, rows, None,
         fingerprint(conn, stock_id, events, dividends, rows[-1].trade_date - timedelta(days=RECENT_DAYS)))
    return "full", len(rows)


LOCK_KEY = 159_001            # pg advisory lock: calc.price_adjusted는 한 번에 하나만 (#183)
BUSY_DELAY_SEC = 300


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    """이미 다른 calc.price_adjusted가 돌고 있으면 시작하지 않고 미룬다 (#183: 같은 종목을 동시에 지우고 쓰면 충돌)."""
    if not ctx.conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]:
        raise DeferJob("다른 수정주가·총수익 계산이 실행 중", BUSY_DELAY_SEC)
    try:
        return _handle(ctx, params)
    finally:
        ctx.conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


def _handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    codes = params.get("stock_codes")
    full = bool(params.get("full"))
    if codes:
        stocks = ctx.conn.execute("SELECT id, stock_code FROM stock WHERE stock_code = ANY(%s) ORDER BY id",
                                  (list(codes),)).fetchall()
    else:
        stocks = ctx.conn.execute(
            "SELECT s.id, s.stock_code FROM stock s WHERE EXISTS (SELECT 1 FROM daily_price p WHERE p.stock_id = s.id) "
            "ORDER BY s.id").fetchall()
    counts = {"full": 0, "recent": 0, "empty": 0}
    written = success = 0
    for stock_id, code in stocks:
        try:
            mode, n = process(ctx.conn, stock_id, full=full)
            ctx.resolve(code)
            ctx.checkpoint()
            counts[mode] += 1
            written += n
            success += 1
        except DeferJob:
            raise
        except Exception as e:  # noqa: BLE001 - 종목 하나 실패는 기록하고 다음 종목으로
            ctx.discard()
            log.warning("수정주가·총수익 계산 실패 %s: %s", code, e, extra={
                "event": "target_failed", "stock_code": code, "error_code": type(e).__name__})
            ctx.record_failure(code, tr_id=JOB_TYPE, error_code=type(e).__name__, error_message=str(e))
            ctx.checkpoint()
    log.info("수정주가·총수익: 종목 %d개 (전체 %d, 최근 %d, 일봉 없음 %d), 쓴 행 %d", len(stocks), counts["full"],
             counts["recent"], counts["empty"], written, extra={
                 "event": "price_adjusted_summary", "total_count": len(stocks), "success_count": success,
                 "count": written})
    return JobResult(total_count=len(stocks), success_count=success)
