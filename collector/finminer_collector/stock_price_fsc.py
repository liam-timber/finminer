"""금융위원회_주식시세정보 V3 (#185). 공공데이터포털 getStockPriceInfo_V3 → daily_price_fsc (원천, 받은 그대로).

- 2020-01-02부터 제공 (12/30 실호출: 2019-12-30은 0건). 하루 전 종목(코스피·코스닥·코넥스)을 basDt 하나로 받는다.
- 쓰임: 날짜별 시장 구분(KONEX 포함) → 이전상장일 판단(ls.price_adjustment, #185), 시점 유니버스, LS 일봉 대조
- 날마다 맞춘다: 받은 행은 upsert, 그날 이 출처 행 중 이번에 없는 행은 지운다. 0건이면(휴장·아직 안 올라옴) 그대로 둔다
- 주말은 부르지 않는다. 날마다 커밋한다 (#133)
- 자료가 언제 올라오는지(다음 거래일 몇 시) 확인 필요 → 매일 최근 10일을 다시 받는다 (cron)

작업: datagokr.stock_price
  params: {"from": "2020-01-02", "to": "2026-12-30"} 또는 target_date + {"lookback_days": 10}
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from .jobparams import resolve_range
from .jobqueue import JobContext, JobResult
from .jobs import register
from .sources.datagokr import DataGoKrClient

log = logging.getLogger(__name__)

JOB_TYPE = "datagokr.stock_price"
SOURCE = "DATA_GO_KR"
FIRST_DAY = date(2020, 1, 2)   # 제공 시작 (이전 날짜는 부르지 않는다)
MARKETS = {"KOSPI", "KOSDAQ", "KONEX"}


@dataclass(frozen=True)
class Quote:
    isin: str
    trade_date: date
    stock_code: str
    name: str
    market: str
    open_price: int | None
    high_price: int | None
    low_price: int | None
    close_price: int
    change: int | None
    change_rate: Decimal | None
    volume: int | None
    trading_value: int | None
    listed_shares: int | None
    market_cap: int | None


COLUMNS = ["isin", "trade_date", "stock_code", "name", "market", "open_price", "high_price", "low_price", "close_price",
           "change", "change_rate", "volume", "trading_value", "listed_shares", "market_cap"]
SQL_TYPES = ["varchar", "date", "varchar", "varchar", "varchar", "int", "int", "int", "int",
             "int", "numeric", "bigint", "bigint", "bigint", "bigint"]


def _int(v: Any) -> int | None:
    s = str(v if v is not None else "").strip()
    return int(s) if s and s.lstrip("-").isdigit() else None


def _dec(v: Any) -> Decimal | None:
    s = str(v if v is not None else "").strip()
    try:
        return Decimal(s) if s else None
    except InvalidOperation:
        return None


def to_quotes(items: Iterable[dict[str, Any]]) -> list[Quote]:
    """응답 행 → Quote. 시장 구분이 셋이 아니거나 종가가 없으면 오류 (모르는 값을 조용히 버리지 않는다)."""
    out: dict[tuple[str, date], Quote] = {}
    for it in items:
        isin = str(it.get("isinCd") or "").strip()
        market = str(it.get("mrktCtg") or "").strip()
        close = _int(it.get("clpr"))
        if len(isin) != 12 or market not in MARKETS or close is None:
            raise ValueError(f"주식시세 행을 읽을 수 없음: {it}")
        d = datetime.strptime(str(it.get("basDt")), "%Y%m%d").date()
        out[(isin, d)] = Quote(isin, d, str(it.get("srtnCd") or "").strip(), str(it.get("itmsNm") or "").strip()[:200],
                               market, _int(it.get("mkp")), _int(it.get("hipr")), _int(it.get("lopr")), close,
                               _int(it.get("vs")), _dec(it.get("fltRt")), _int(it.get("trqu")), _int(it.get("trPrc")),
                               _int(it.get("lstgStCnt")), _int(it.get("mrktTotAmt")))
    return list(out.values())


def save_day(conn: psycopg.Connection, day: date, rows: Sequence[Quote]) -> tuple[int, int]:
    """(넣거나 바뀐 행, 지운 행). 그날의 이 출처 행을 이번에 받은 것과 똑같이 맞춘다."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM daily_price_fsc WHERE trade_date = %s AND source = %s AND NOT (isin = ANY(%s))",
                    (day, SOURCE, [r.isin for r in rows]))
        removed = cur.rowcount
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in COLUMNS[2:])
        unnest = ", ".join(f"%s::{t}[]" for t in SQL_TYPES)
        cur.execute(
            f"""INSERT INTO daily_price_fsc ({", ".join(COLUMNS)}, source)
                SELECT *, %s FROM unnest({unnest})
                ON CONFLICT (isin, trade_date) DO UPDATE SET {updates}, source = EXCLUDED.source, collected_at = now()
                WHERE ({", ".join(f"daily_price_fsc.{c}" for c in COLUMNS[2:])})
                      IS DISTINCT FROM ({", ".join(f"EXCLUDED.{c}" for c in COLUMNS[2:])})""",
            (SOURCE, *([getattr(r, c) for r in rows] for c in COLUMNS)))
        changed = cur.rowcount
    return changed, removed


def days_between(start: date, end: date) -> list[date]:
    start = max(start, FIRST_DAY)
    return [start + timedelta(days=i) for i in range((end - start).days + 1)
            if (start + timedelta(days=i)).weekday() < 5]


client_factory: Callable[[JobContext], DataGoKrClient] = lambda ctx: DataGoKrClient(ctx.redis, ctx.settings)  # noqa: E731


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    start, end = resolve_range(params, ctx.job.target_date_value, JOB_TYPE)
    days = days_between(start, end)
    client = client_factory(ctx)
    loaded = rows_total = changed = removed = 0
    try:
        for day in days:
            rows = to_quotes(client.stock_prices(day.strftime("%Y%m%d")))
            if not rows:   # 휴장이거나 아직 안 올라옴: 있던 행을 지우지 않는다
                continue
            c, r = save_day(ctx.conn, day, rows)
            ctx.checkpoint()
            loaded += 1
            rows_total += len(rows)
            changed += c
            removed += r
    finally:
        client.close()
    log.info("주식시세(금융위): %s~%s 평일 %d일 중 자료 있는 날 %d일, %d행 (바뀐 행 %d, 지운 행 %d)", start, end, len(days),
             loaded, rows_total, changed, removed, extra={
                 "event": "stock_price_fsc_summary", "total_count": len(days), "success_count": loaded,
                 "count": rows_total, "ignored_count": removed,
                 "first_date": start.isoformat(), "last_date": end.isoformat()})
    return JobResult(total_count=len(days), success_count=loaded)
