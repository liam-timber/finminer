"""원주가 일봉 수집 (LS t8410 → daily_price, #14).

- 요청: gubun=2(일), sujung=N(수정주가 미적용 = 원주가), qrycnt=500, comp_yn=N. t8410은 KRX 값이다
  (실측: 005930 2026-12-21 거래량이 t1717 exchgubun=K 값과 같음).
- 응답은 최근 구간부터 500일씩. OutBlock.cts_date를 다음 요청에 넣고 tr_cont=Y로 이어 받는다.
- LS 일봉은 1985-01-04부터 있다 (실측 005930). 그 이후 상장 종목은 첫 거래일 = 상장일로 보고
  stock.listed_date가 비어 있으면 채운다. 1985년 이전부터 상장된 종목은 상장일을 알 수 없어 비워 둔다.
- 원본(받은 그대로) 저장. 수정주가는 #20에서 ls_jongchk(수정구분)·ls_rate(수정비율)·ls_pricechk로 계산한다.
- OHLC가 앞뒤가 안 맞는 날(저가 > 시가 등)은 저장은 하고 종목마다 한 줄로 요약해 경고한다.
- 상장폐지 종목은 LS가 주지 않는다 (실측 한진해운 117930: "해당자료가 없습니다"). 폐지 종목은 다른 출처 필요 (#53).

작업: ls.daily_price
  params: {"stock_codes": [...] (없으면 그날 상장 중 전 종목), "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}
  from/to가 없으면 작업의 target_date 하루.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg

from .db import stock_periods, upsert
from .jobqueue import JobContext, JobResult
from .jobs import register
from .sources.ls import LsClient, LsResponse

log = logging.getLogger(__name__)

TR_CD = "t8410"
SOURCE = "LS"
JOB_TYPE = "ls.daily_price"
PAGE_SIZE = 500
LS_HISTORY_START = date(1985, 1, 4)   # LS t8410 일봉 시작일 (실측)
ANOMALY_EXAMPLES = 3

UPDATE_COLUMNS = ["open_price", "high_price", "low_price", "close_price", "volume", "trading_value_mil",
                  "ls_jongchk", "ls_pricechk", "ls_rate", "source", "collected_at"]


@dataclass(frozen=True)
class Bar:
    trade_date: date
    open_price: int | None
    high_price: int | None
    low_price: int | None
    close_price: int
    volume: int
    trading_value_mil: int
    ls_jongchk: int
    ls_pricechk: int
    ls_rate: Decimal

    def anomaly(self) -> str | None:
        """OHLC가 서로 맞지 않으면 설명. 거래가 없어 시고저가 없는 날(None)은 검사하지 않는다."""
        if self.open_price is None or self.high_price is None or self.low_price is None:
            return None
        prices = (self.open_price, self.high_price, self.low_price, self.close_price)
        if min(prices) <= 0:
            return f"0 이하 가격 {prices}"
        if not (self.low_price <= min(self.open_price, self.close_price)
                and max(self.open_price, self.close_price) <= self.high_price):
            return f"시{self.open_price} 고{self.high_price} 저{self.low_price} 종{self.close_price}"
        if self.volume < 0:
            return f"거래량 {self.volume}"
        return None


def _price(value: Any) -> int | None:
    v = int(value)
    return v if v > 0 else None


def parse_rows(rows: Sequence[dict[str, Any]]) -> list[Bar]:
    """t8410OutBlock1 행들을 Bar로. 종가가 없는(0) 행은 뺀다."""
    bars = []
    for row in rows:
        close = int(row["close"])
        if close <= 0:
            continue
        bars.append(Bar(
            trade_date=datetime.strptime(row["date"], "%Y%m%d").date(),
            open_price=_price(row["open"]),
            high_price=_price(row["high"]),
            low_price=_price(row["low"]),
            close_price=close,
            volume=int(row["jdiff_vol"]),
            trading_value_mil=int(row["value"]),
            ls_jongchk=int(row["jongchk"]),
            ls_pricechk=int(row["pricechk"]),
            ls_rate=Decimal(str(row["rate"])),
        ))
    return bars


def fetch_range(client: LsClient, stock_code: str, start: date, end: date) -> list[Bar]:
    """start~end(포함) 원주가 일봉, 날짜 오름차순."""
    def next_block(block: dict[str, Any], response: LsResponse) -> dict[str, Any]:
        cts = (response.body.get("t8410OutBlock") or {}).get("cts_date", "")
        return {"t8410InBlock": {**block["t8410InBlock"], "cts_date": cts}}

    first = {"t8410InBlock": {
        "shcode": stock_code, "gubun": "2", "qrycnt": PAGE_SIZE,
        "sdate": start.strftime("%Y%m%d"), "edate": end.strftime("%Y%m%d"),
        "cts_date": "", "comp_yn": "N", "sujung": "N",
    }}
    bars: dict[date, Bar] = {}
    for response in client.paginate(TR_CD, first, next_in_block=next_block):
        for bar in parse_rows(response.body.get("t8410OutBlock1") or []):
            if start <= bar.trade_date <= end:
                bars[bar.trade_date] = bar
        if not (response.body.get("t8410OutBlock") or {}).get("cts_date"):
            break
    return [bars[d] for d in sorted(bars)]


def log_anomalies(stock_code: str, bars: Sequence[Bar]) -> int:
    found = [(bar, problem) for bar in bars if (problem := bar.anomaly())]
    if found:
        dates = [b.trade_date for b, _ in found]
        examples = "; ".join(f"{b.trade_date}: {p}" for b, p in found[:ANOMALY_EXAMPLES])
        log.warning("t8410 %s: OHLC가 맞지 않는 날 %d일 (%s~%s). 예: %s", stock_code, len(found),
                    min(dates), max(dates), examples, extra={
                        "event": "price_anomaly", "tr_cd": TR_CD, "stock_code": stock_code, "count": len(found),
                        "first_date": min(dates).isoformat(), "last_date": max(dates).isoformat()})
    return len(found)


def save(conn: psycopg.Connection, stock_code: str, bars: Sequence[Bar], *, full_history: bool) -> int:
    """날짜마다 그날 그 코드였던 종목에 저장. full_history면 첫 거래일로 상장일을 채운다."""
    log_anomalies(stock_code, bars)
    periods = stock_periods(conn, stock_code)
    by_stock: dict[int, list[Bar]] = {}
    skipped = 0
    for bar in bars:
        stock_id = next((p.id for p in periods if p.active_on(bar.trade_date)), None)
        if stock_id is None:
            skipped += 1
            continue
        by_stock.setdefault(stock_id, []).append(bar)
    if skipped:
        log.warning("t8410 %s: 상장 기간에 맞는 종목이 없어 %d일 건너뜀", stock_code, skipped)

    count = 0
    for stock_id, stock_bars in by_stock.items():
        rows = [{
            "stock_id": stock_id, "trade_date": b.trade_date,
            "open_price": b.open_price, "high_price": b.high_price, "low_price": b.low_price,
            "close_price": b.close_price, "volume": b.volume, "trading_value_mil": b.trading_value_mil,
            "ls_jongchk": b.ls_jongchk, "ls_pricechk": b.ls_pricechk, "ls_rate": b.ls_rate, "source": SOURCE,
        } for b in stock_bars]
        count += upsert(conn, "daily_price", rows, ["stock_id", "trade_date"], update_columns=UPDATE_COLUMNS)

    if full_history and bars and len(by_stock) == 1:
        first_day = bars[0].trade_date
        if first_day > LS_HISTORY_START:  # 1985-01-04에 이미 있던 종목은 실제 상장일을 모른다
            stock_id = next(iter(by_stock))
            conn.execute("UPDATE stock SET listed_date = %s WHERE id = %s AND listed_date IS NULL",
                         (first_day, stock_id))
    return count


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], LsClient] = lambda ctx: LsClient(ctx.redis, ctx.settings)  # noqa: E731


def _date_param(value: str | None, fallback: date | None, name: str) -> date:
    if value:
        return date.fromisoformat(value)
    if fallback is None:
        raise ValueError(f"{JOB_TYPE}: params.{name} 또는 target_date가 필요합니다")
    return fallback


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    start = _date_param(params.get("from"), ctx.job.target_date_value, "from")
    end = _date_param(params.get("to"), ctx.job.target_date_value, "to")
    if start > end:
        raise ValueError(f"{JOB_TYPE}: from({start})이 to({end})보다 늦습니다")
    full_history = start <= LS_HISTORY_START

    codes: list[str] = params.get("stock_codes") or _active_codes(ctx.conn, end)
    client = client_factory(ctx)
    success = 0
    try:
        for code in codes:
            try:
                bars = fetch_range(client, code, start, end)
                save(ctx.conn, code, bars, full_history=full_history)
                ctx.resolve(code)
                success += 1
            except Exception as e:  # noqa: BLE001 - 종목 하나 실패는 기록하고 다음 종목으로
                log.warning("t8410 실패 %s: %s", code, e, extra={
                    "event": "target_failed", "tr_cd": TR_CD, "stock_code": code, "error_code": type(e).__name__})
                ctx.record_failure(code, tr_id=TR_CD, error_code=type(e).__name__, error_message=str(e))
    finally:
        client.close()
    return JobResult(total_count=len(codes), success_count=success)


def _active_codes(conn: psycopg.Connection, as_of: date) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT stock_code FROM stock
            WHERE (listed_date IS NULL OR listed_date <= %(d)s)
              AND (delisted_date IS NULL OR delisted_date > %(d)s)
            ORDER BY stock_code
            """,
            {"d": as_of},
        )
        return [code for (code,) in cur.fetchall()]
