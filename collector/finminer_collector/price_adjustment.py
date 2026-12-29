"""기준가와 수정주가 계수 (LS t1305 → daily_price.base_price, price_adjustment_event, #20).

수정주가 = 원주가 × (그 날보다 뒤에 있는 이벤트 ratio의 곱). 이 모듈은 이벤트(날짜, ratio)만 만든다.
계산은 calc.price_adjusted가 daily_price_adjusted에 저장하고 API는 그 테이블을 읽는다 (#159).

- 기준가 = t1305 종가 - 전일대비(부호 포함). 평소엔 전일 종가와 같고, 다르면 권리락·분할·병합 등 이벤트.
  ratio = 기준가 / 전일 종가 (거래소 수정 계수 정의, 원 단위 정수 나눗셈이라 반올림 오차 없음) → BASE_PRICE.
- 기준가는 원천 값으로 daily_price.base_price에 저장한다. 계산 방식이 바뀌어도 다시 받지 않는다.
  t1305 종가가 daily_price(t8410 원주가) 종가와 다른 날은 기준가를 믿을 수 없어 저장하지 않고 경고한다.
- 기준가가 없는 날(t1305가 주지 않는 오래된 기간 등)은 원주가 행의 LS rate로 1 + rate/100 → LS_RATE.
  rate는 소수 둘째 자리(%) 반올림이라 이벤트마다 약 0.005% 오차가 있다 (V4 시험: 000040).
- LS 표시(jongchk·rate)와 맞춰 본다 (events_from): rate가 있는 날은 기준가 비율이 rate 반올림 범위 안일 때만 기준가,
  아니면 rate. 표시 없는 기준가 차이는 NXT 개장(2025-03-04) 전에만 이벤트 (t1305 최근 구간 전일대비가 KRX 기준이 아님).
  기준가 차이가 2원 이하이고 수정구분 사유 비트(아래 4비트)가 없으면 LS 비율이 있어도 이벤트가 아니다 (#162, #164:
  저가 시기 1원 차이가 5~7% 이벤트로 거의 매일 잡혔다. 014160 2002년 등 약 50종목, 수정구분 0x40000000만 있음)
- 검증: 기준가와 rate가 맞지 않은 날 adjust_rate_mismatch, 무시한 날 base_unflagged_ignored.
- 저장: 받은 구간 [from, to] 안의 그 종목 이벤트를 지우고 다시 만든다 (멱등, 사라진 이벤트도 정리).

t1305 응답 형식 (명세 기준, 실측 확인 필요): 최근 날짜부터 cnt개씩, 다음 페이지는 OutBlock.date를 InBlock.date에 넣는다.
sign 1 상한, 2 상승, 3 보합, 4 하한, 5 하락. change는 부호 없는 값으로 보고 sign으로 부호를 붙인다.

작업: ls.price_adjustment
  params: ls.daily_price와 같다 ({"stock_codes": [...], "from", "to"} 또는 target_date + lookback_days).
  원주가(daily_price)가 먼저 있어야 한다. 그 행에 기준가만 채운다 (ls.daily_price 뒤에 돈다).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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
TR_CD = "t1305"
SOURCE = "LS"
METHOD_BASE = "BASE_PRICE"
METHOD_RATE = "LS_RATE"
PAGE_SIZE = 500                  # t1305 cnt (명세에 최대값 없음, t8410 비압축 최대와 같게. 확인 필요)
MAX_PAGES = 80                   # 500 × 80 = 40,000거래일 (1985년부터 약 10,500일)
PREV_LOOKBACK = timedelta(days=40)  # 구간 첫날의 전일 종가를 찾으려고 앞으로 더 읽는 기간 (긴 거래정지 대비)
RATE_ROUNDING = Decimal("0.00005")  # rate 소수 둘째 자리(%) → 비율 ±0.00005
RATIO_PLACES = Decimal("1e-10")     # NUMERIC(20,10)
NXT_START = date(2025, 3, 4)        # 넥스트레이드 개장. 이후 LS 표시 없는 기준가 차이는 이벤트로 쓰지 않는다
SMALL_DIFF_WON = 2                  # 기준가가 전일 종가와 이만큼(원) 이하로만 다르고 사유 비트가 없으면 이벤트 아님 (#162, #164)
# LS 수정구분(jongchk) 아래 4비트 = 사유로 보인다 (명세에 정의 없음, 실제 이벤트로 추정 #164):
# 1 권리락, 2 배당락, 4 액면분할 (삼성전자 2018-05-04 = 0x40001004), 8 액면병합·감자
REASON_BITS = 0xF
EXAMPLES = 3


@dataclass(frozen=True)
class BaseRow:
    """t1305 하루. base_price = close - 부호 붙인 전일대비."""
    trade_date: date
    close_price: int
    base_price: int


@dataclass(frozen=True)
class Event:
    event_date: date
    ratio: Decimal
    ratio_error: Decimal
    method: str
    ls_jongchk: int | None = None
    ls_rate: Decimal | None = None


def signed_change(sign: Any, change: Any) -> int:
    value = abs(int(change))
    s = str(sign).strip()
    if s in ("4", "5"):
        return -value
    if s == "3":
        return 0
    return value


def parse_rows(rows: Sequence[dict[str, Any]]) -> list[BaseRow]:
    """t1305OutBlock1 → BaseRow. 종가가 없는(0) 행은 뺀다."""
    out = []
    for r in rows:
        close = int(r["close"])
        if close <= 0:
            continue
        out.append(BaseRow(datetime.strptime(r["date"], "%Y%m%d").date(), close,
                           close - signed_change(r["sign"], r["change"])))
    return out


def fetch_range(client: LsClient, stock_code: str, start: date, end: date) -> list[BaseRow]:
    """start~end(포함) 기준가, 날짜 오름차순. t1305는 최근부터 주므로 start보다 이른 날이 나오면 멈춘다."""
    block = {"shcode": stock_code, "dwmcode": 1, "date": "", "idx": 0, "cnt": PAGE_SIZE, "exchgubun": "K"}
    rows: dict[date, BaseRow] = {}
    cont, key = "N", ""
    for _ in range(MAX_PAGES):
        response = client.call(TR_CD, {"t1305InBlock": block}, tr_cont=cont, tr_cont_key=key)
        page = parse_rows(response.body.get("t1305OutBlock1") or [])
        new = [r for r in page if r.trade_date not in rows]
        for r in new:
            rows[r.trade_date] = r
        next_date = str((response.body.get("t1305OutBlock") or {}).get("date") or "").strip()
        if not new or not next_date or min(r.trade_date for r in page) < start:
            break
        block = {**block, "date": next_date}
        cont, key = "Y", response.tr_cont_key
    else:
        log.warning("t1305 %s: %d페이지를 넘어 멈춤 (가장 이른 %s)", stock_code, MAX_PAGES, min(rows) if rows else None)
    return [rows[d] for d in sorted(rows) if start <= d <= end]


# ── 이벤트 계산 (순수 함수) ─────────────────────────────

@dataclass(frozen=True)
class PriceRow:
    trade_date: date
    close_price: int
    base_price: int | None
    ls_jongchk: int | None
    ls_rate: Decimal | None
    volume: int | None = None


@dataclass(frozen=True)
class Decision:
    events: list[Event]
    disagreements: list[tuple[date, str]]   # 기준가와 LS rate가 맞지 않은 날 (rate를 씀)
    ignored: list[date]                     # 기준가만 다른 날 중 쓰지 않은 날 (표시 없는 NXT 개장 뒤·거래량 0, 사유 없는 2원 이하)


def _rate_event(cur: PriceRow) -> Event:
    ratio = (1 + cur.ls_rate / 100).quantize(RATIO_PLACES)
    return Event(cur.trade_date, ratio, (RATE_ROUNDING / ratio).quantize(RATIO_PLACES), METHOD_RATE,
                 cur.ls_jongchk or None, cur.ls_rate)


def events_from(rows: Sequence[PriceRow], start: date) -> Decision:
    """rows(날짜 오름차순, 구간 첫날의 전일 포함)에서 start 이후 이벤트.

    - LS rate가 있는 날: 기준가 비율이 rate 반올림 범위 안이면 기준가 비율(정확), 아니면 rate.
    - LS 표시(jongchk·rate)가 없는데 기준가 ≠ 전일 종가: NXT 개장 전이면 이벤트(BASE_PRICE), 뒤면 무시.
      실측 (#20): t1305는 2026-09-15 이후 구간에서 전일대비가 KRX 전일 종가 기준이 아니라
      (통합 시세 기준으로 보임, 확인 필요) 거의 매일 기준가가 전일 종가와 다르다. 5종목 모두 같은 날부터.
    - 거래량 0인 날(표시 없음)도 무시: 종가가 체결가가 아니라 기세인데 t1305 전일대비가 0이라
      기준가 = 그날 종가 ≠ 전일 종가가 된다 (실측 000050 2003-01-06, 2003-02-24).
    - 기준가 차이가 SMALL_DIFF_WON(2원) 이하이고 수정구분 사유 비트(REASON_BITS)가 없으면 무시 (#162, #164).
      저가 시기(예: 014160 2002년 16~21원)에는 1원 차이가 5~7% 비율이 되어 거의 매일 가짜 이벤트가 됐고,
      LS도 그날 rate(6.67% 등)와 수정구분 0x40000000(사유 비트 없음)을 붙였다 (약 50종목 6,100개).
      2원 이하 차이로는 실제 분할·감자가 생길 수 없다. 사유 비트가 있으면(저가주 권리락 등) 그대로 이벤트.
      LS rate와 기준가가 맞지 않는 날은 이 규칙과 상관없이 rate를 쓴다.
    - LS jongchk만 있고 rate가 없는 날은 기준가 비율.
    - 기준가가 없는 날: rate가 있으면 rate.
    """
    events: list[Event] = []
    disagreements: list[tuple[date, str]] = []
    ignored: list[date] = []
    for prev, cur in zip(rows, rows[1:]):
        if cur.trade_date < start:
            continue
        has_rate = cur.ls_rate is not None and cur.ls_rate != 0 and cur.ls_rate > -100
        flagged = has_rate or bool(cur.ls_jongchk)
        base_ok = cur.base_price is not None and cur.base_price > 0 and prev.close_price > 0
        if not base_ok:
            if has_rate:
                events.append(_rate_event(cur))
            continue
        if cur.base_price == prev.close_price:
            if has_rate:
                events.append(_rate_event(cur))
                disagreements.append((cur.trade_date, f"rate {cur.ls_rate}%인데 기준가 = 전일 종가"))
            continue
        ratio = (Decimal(cur.base_price) / Decimal(prev.close_price)).quantize(RATIO_PLACES)
        base_event = Event(cur.trade_date, ratio, Decimal(0), METHOD_BASE, cur.ls_jongchk or None, cur.ls_rate or None)
        tick_noise = (abs(cur.base_price - prev.close_price) <= SMALL_DIFF_WON
                      and ((cur.ls_jongchk or 0) & REASON_BITS) == 0)
        if has_rate:
            if abs(ratio - (1 + cur.ls_rate / 100)) > RATE_ROUNDING + Decimal("1e-9"):
                events.append(_rate_event(cur))
                disagreements.append((cur.trade_date, f"기준가 비율 {ratio} vs rate {cur.ls_rate}%"))
            elif tick_noise:
                ignored.append(cur.trade_date)
            else:
                events.append(base_event)
        elif (flagged or (cur.trade_date < NXT_START and cur.volume != 0)) and not tick_noise:
            events.append(base_event)
        else:
            ignored.append(cur.trade_date)
    return Decision(events, disagreements, ignored)


# ── DB ─────────────────────────────────────────────────

def load_prices(conn: psycopg.Connection, stock_ids: Sequence[int], start: date, end: date) -> dict[int, list[PriceRow]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT stock_id, trade_date, close_price, base_price, ls_jongchk, ls_rate, volume FROM daily_price
            WHERE stock_id = ANY(%(ids)s) AND trade_date BETWEEN %(s)s AND %(e)s
            ORDER BY stock_id, trade_date
            """,
            {"ids": list(stock_ids), "s": start, "e": end},
        )
        out: dict[int, list[PriceRow]] = {}
        for stock_id, *rest in cur.fetchall():
            out.setdefault(stock_id, []).append(PriceRow(*rest))
        return out


def save_base_prices(conn: psycopg.Connection, stock_id: int, values: Sequence[tuple[date, int]]) -> None:
    if values:
        with conn.cursor() as cur:
            cur.executemany("UPDATE daily_price SET base_price = %s WHERE stock_id = %s AND trade_date = %s",
                            [(base, stock_id, d) for d, base in values])


def save_events(conn: psycopg.Connection, stock_id: int, start: date, end: date, events: Sequence[Event]) -> None:
    """구간 안 이벤트를 지우고 다시 넣는다."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM price_adjustment_event WHERE stock_id = %s AND event_date BETWEEN %s AND %s",
                    (stock_id, start, end))
        if events:
            cur.executemany(
                """INSERT INTO price_adjustment_event
                   (stock_id, event_date, ratio, ratio_error, method, ls_jongchk, ls_rate, source)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                [(stock_id, e.event_date, e.ratio, e.ratio_error, e.method, e.ls_jongchk, e.ls_rate, SOURCE)
                 for e in events])


# ── 종목 하나 ───────────────────────────────────────────

@dataclass(frozen=True)
class StockSummary:
    base_events: int
    rate_events: int
    close_mismatches: int
    rate_disagreements: int
    ignored: int = 0


def process(conn: psycopg.Connection, client: LsClient, stock_code: str, start: date, end: date) -> StockSummary:
    fetched = {r.trade_date: r for r in fetch_range(client, stock_code, start, end)}
    periods = stock_periods(conn, stock_code)
    prices = load_prices(conn, [p.id for p in periods], start - PREV_LOOKBACK, end)

    base_total = rate_total = mismatch_total = disagree_total = ignored_total = 0
    for stock_id, rows in prices.items():
        # 1) 기준가 저장: t1305 종가가 원주가와 같은 날만
        to_save, mismatched = [], []
        for r in rows:
            got = fetched.get(r.trade_date)
            if got is None or r.trade_date < start:
                continue
            if got.close_price == r.close_price:
                to_save.append((r.trade_date, got.base_price))
            else:
                mismatched.append((r.trade_date, r.close_price, got.close_price))
        save_base_prices(conn, stock_id, to_save)
        saved = dict(to_save)
        rows = [PriceRow(r.trade_date, r.close_price, saved.get(r.trade_date, r.base_price), r.ls_jongchk, r.ls_rate,
                         r.volume) for r in rows]

        # 2) 이벤트 다시 만들기
        decision = events_from(rows, start)
        events, disagreements = decision.events, decision.disagreements
        save_events(conn, stock_id, start, end, events)
        ignored_total += len(decision.ignored)
        if decision.ignored:
            log.info("t1305 %s: 기준가만 다른 날 %d일은 이벤트로 쓰지 않음 (표시 없는 NXT 개장 뒤·거래량 0, 사유 없는 2원 이하, %s~%s)", stock_code,
                     len(decision.ignored), decision.ignored[0], decision.ignored[-1],
                     extra={"event": "base_unflagged_ignored", "tr_cd": TR_CD, "stock_code": stock_code,
                            "count": len(decision.ignored), "first_date": decision.ignored[0].isoformat(),
                            "last_date": decision.ignored[-1].isoformat()})

        base_total += sum(e.method == METHOD_BASE for e in events)
        rate_total += sum(e.method == METHOD_RATE for e in events)
        mismatch_total += len(mismatched)
        disagree_total += len(disagreements)
        _log_close_mismatches(stock_code, mismatched)
        _log_disagreements(stock_code, disagreements)
    return StockSummary(base_total, rate_total, mismatch_total, disagree_total, ignored_total)


def _log_close_mismatches(stock_code: str, found: Sequence[tuple[date, int, int]]) -> None:
    if not found:
        return
    examples = "; ".join(f"{d} 원주가{a} t1305{b}" for d, a, b in found[:EXAMPLES])
    log.warning("t1305 %s: 종가가 원주가와 다른 날 %d일 (기준가 저장 안 함). 예: %s", stock_code, len(found), examples,
                extra={"event": "base_close_mismatch", "tr_cd": TR_CD, "stock_code": stock_code, "count": len(found),
                       "first_date": found[0][0].isoformat(), "last_date": found[-1][0].isoformat()})


def _log_disagreements(stock_code: str, found: Sequence[tuple[date, str]]) -> None:
    if not found:
        return
    examples = "; ".join(f"{d} {why}" for d, why in found[:EXAMPLES])
    log.warning("t1305 %s: 기준가 이벤트와 LS rate가 다른 날 %d일. 예: %s", stock_code, len(found), examples,
                extra={"event": "adjust_rate_mismatch", "tr_cd": TR_CD, "stock_code": stock_code, "count": len(found),
                       "first_date": found[0][0].isoformat(), "last_date": found[-1][0].isoformat()})


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], LsClient] = lambda ctx: LsClient(ctx.redis, ctx.settings)  # noqa: E731


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    start, end = resolve_range(params, ctx.job.target_date_value, JOB_TYPE)
    codes: list[str] = params.get("stock_codes") or daily_price._active_codes(ctx.conn, end)
    client = client_factory(ctx)
    success = base_total = rate_total = mismatch_total = disagree_total = ignored_total = 0
    try:
        for code in codes:
            try:
                summary = process(ctx.conn, client, code, start, end)
                base_total += summary.base_events
                rate_total += summary.rate_events
                mismatch_total += summary.close_mismatches
                disagree_total += summary.rate_disagreements
                ignored_total += summary.ignored
                ctx.resolve(code)
                ctx.checkpoint()
                success += 1
            except Exception as e:  # noqa: BLE001 - 종목 하나 실패는 기록하고 다음 종목으로
                ctx.discard()
                log.warning("t1305 실패 %s: %s", code, e, extra={
                    "event": "target_failed", "tr_cd": TR_CD, "stock_code": code, "error_code": type(e).__name__})
                ctx.record_failure(code, tr_id=TR_CD, error_code=type(e).__name__, error_message=str(e))
                ctx.checkpoint()
    finally:
        client.close()
    log.info("수정 계수: 기준가 이벤트 %d개, rate 이벤트 %d개, 종가 불일치 %d일, rate와 다른 날 %d일, "
             "표시 없어 무시 %d일 (%s~%s, 종목 %d개)",
             base_total, rate_total, mismatch_total, disagree_total, ignored_total, start, end, len(codes), extra={
                 "event": "adjust_summary", "base_events": base_total, "rate_events": rate_total,
                 "mismatch_count": mismatch_total, "count": disagree_total, "ignored_count": ignored_total,
                 "first_date": start.isoformat(), "last_date": end.isoformat()})
    return JobResult(total_count=len(codes), success_count=success)
