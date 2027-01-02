"""지수 일봉 (LS t8429 업종차트 일주월 → market_index, index_daily, #26).

- 요청: gubun=2(일), qrycnt=500, comp_yn=N, edate=구간 끝. 응답은 최근부터 500일씩, OutBlock.cts_date로 이어 받는다
  (t8410 일봉과 같은 방식). 구간 시작보다 이른 날이 나오면 멈춘다.
- 실측 (2027-01-02): 코스피 001 1989-01-26부터(20페이지), 코스닥 301 1996-07-01부터(16페이지).
  거래량 jdiff_vol·거래대금 value는 받은 단위 그대로 (천 주·백만 원으로 보임, 확인 필요)
- 지수 목록은 INDEXES. market이 있는 지수가 그 시장의 대표 지수 (종목과 비교할 기본 지수)
- 원본 upsert (같은 지수·날짜는 덮어씀). 지수마다 커밋 (#133)

작업: ls.index_daily
  params: {"index_codes": ["001", "301"] (없으면 INDEXES 전부), "from", "to"} 또는 target_date + lookback_days
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg

from .db import upsert
from .jobparams import resolve_range
from .jobqueue import JobContext, JobResult
from .jobs import register
from .sources.ls import LsClient

log = logging.getLogger(__name__)

JOB_TYPE = "ls.index_daily"
TR_CD = "t8429"
SOURCE = "LS"
PAGE_SIZE = 500
MAX_PAGES = 40     # 500 × 40 = 2만 일 (코스피 1989~ 약 1만 일)


@dataclass(frozen=True)
class IndexSpec:
    code: str
    name: str
    market: str | None


# 수집할 지수. 이름은 t8424 hname 그대로 (코스피는 LS 이름이 "종합"이라 시장명을 붙이지 않고 그대로 둔다)
INDEXES: dict[str, IndexSpec] = {
    "001": IndexSpec("001", "종합", "KOSPI"),
    "301": IndexSpec("301", "코스닥 종합", "KOSDAQ"),
}


@dataclass(frozen=True)
class IndexBar:
    trade_date: date
    open_value: Decimal | None
    high_value: Decimal | None
    low_value: Decimal | None
    close_value: Decimal
    volume_k: int | None
    trading_value_mil: int | None


def _dec(v: Any) -> Decimal | None:
    s = str(v if v is not None else "").strip()
    return Decimal(s) if s and Decimal(s) != 0 else None


def _int(v: Any) -> int | None:
    s = str(v if v is not None else "").strip()
    return int(Decimal(s)) if s else None


def parse_bars(rows: list[dict[str, Any]]) -> list[IndexBar]:
    """t8429OutBlock1 → IndexBar. 종가가 없는(0) 행은 뺀다."""
    out = []
    for r in rows:
        close = _dec(r.get("close"))
        if close is None:
            continue
        out.append(IndexBar(datetime.strptime(str(r["date"]), "%Y%m%d").date(), _dec(r.get("open")),
                            _dec(r.get("high")), _dec(r.get("low")), close, _int(r.get("jdiff_vol")),
                            _int(r.get("value"))))
    return out


def fetch_range(client: LsClient, code: str, start: date, end: date) -> list[IndexBar]:
    """start~end(포함) 지수 일봉, 날짜 오름차순."""
    block = {"shcode": code, "gubun": "2", "qrycnt": PAGE_SIZE, "sdate": "", "edate": end.strftime("%Y%m%d"),
             "cts_date": "", "comp_yn": "N"}
    bars: dict[date, IndexBar] = {}
    cont, key = "N", ""
    for _ in range(MAX_PAGES):
        resp = client.call(TR_CD, {"t8429InBlock": block}, tr_cont=cont, tr_cont_key=key)
        page = parse_bars(resp.body.get("t8429OutBlock1") or [])
        new = [b for b in page if b.trade_date not in bars]
        for b in new:
            bars[b.trade_date] = b
        nxt = str((resp.body.get("t8429OutBlock") or {}).get("cts_date") or "").strip()
        if not new or not nxt or resp.tr_cont != "Y" or min(b.trade_date for b in page) <= start:
            break
        block = {**block, "cts_date": nxt}
        cont, key = "Y", resp.tr_cont_key
    else:
        log.warning("t8429 %s: %d페이지를 넘어 멈춤 (가장 이른 %s)", code, MAX_PAGES, min(bars) if bars else None)
    return [bars[d] for d in sorted(bars) if start <= d <= end]


def ensure_index(conn: psycopg.Connection, spec: IndexSpec) -> int:
    return conn.execute(
        """INSERT INTO market_index (code, name, market, source) VALUES (%s, %s, %s, %s)
           ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name, market = EXCLUDED.market
           RETURNING id""", (spec.code, spec.name, spec.market, SOURCE)).fetchone()[0]


def save(conn: psycopg.Connection, index_id: int, bars: list[IndexBar]) -> int:
    rows = [{"index_id": index_id, "trade_date": b.trade_date, "open_value": b.open_value, "high_value": b.high_value,
             "low_value": b.low_value, "close_value": b.close_value, "volume_k": b.volume_k,
             "trading_value_mil": b.trading_value_mil, "source": SOURCE, "collected_at": datetime.now().astimezone()}
            for b in bars]
    return upsert(conn, "index_daily", rows, ["index_id", "trade_date"])


client_factory: Callable[[JobContext], LsClient] = lambda ctx: LsClient(ctx.redis, ctx.settings)  # noqa: E731


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    start, end = resolve_range(params, ctx.job.target_date_value, JOB_TYPE)
    codes = params.get("index_codes") or list(INDEXES)
    unknown = [c for c in codes if c not in INDEXES]
    if unknown:
        raise ValueError(f"{JOB_TYPE}: INDEXES에 없는 지수 코드 {unknown}")
    client = client_factory(ctx)
    success = saved = 0
    try:
        for code in codes:
            try:
                index_id = ensure_index(ctx.conn, INDEXES[code])
                bars = fetch_range(client, code, start, end)
                saved += save(ctx.conn, index_id, bars)
                ctx.resolve(code)
                ctx.checkpoint()
                success += 1
                log.info("지수 %s: %d일 (%s~%s)", code, len(bars), bars[0].trade_date if bars else None,
                         bars[-1].trade_date if bars else None, extra={
                             "event": "index_daily_saved", "tr_cd": TR_CD, "kind": code, "count": len(bars)})
            except Exception as e:  # noqa: BLE001 - 지수 하나 실패는 기록하고 다음으로
                ctx.discard()
                log.warning("지수 %s 실패: %s", code, e, extra={
                    "event": "target_failed", "tr_cd": TR_CD, "kind": code, "error_code": type(e).__name__})
                ctx.record_failure(code, tr_id=TR_CD, error_code=type(e).__name__, error_message=str(e))
                ctx.checkpoint()
    finally:
        client.close()
    log.info("지수 일봉: 지수 %d개 중 %d개, %d행 (%s~%s)", len(codes), success, saved, start, end, extra={
        "event": "index_daily_summary", "total_count": len(codes), "success_count": success, "count": saved,
        "first_date": start.isoformat(), "last_date": end.isoformat()})
    return JobResult(total_count=len(codes), success_count=success)
