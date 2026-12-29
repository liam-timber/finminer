"""DART 회사 마스터와 종목↔회사 매핑 (#125).

재무·공시는 회사(company, DART 고유번호 corp_code) 단위, 시세·배당은 종목(stock) 단위다.
고유번호 ↔ 회사는 1:1, 종목 → 회사는 N:1 (보통주·우선주가 같은 회사). 이 작업이 stock.company_id를 채워야
재무(#17)·공시(#16)를 종목에 붙일 수 있다.

1. corpCode.xml (호출 1번): 전체 회사의 고유번호·회사명·상장 보통주 종목코드
2. 보통주 등: 상장 중인 종목의 종목코드로 연결
   - corpCode.xml의 종목코드는 지금 상장된 증권 기준이다. 종목코드는 폐지 뒤 재사용될 수 있어
     상장폐지된 종목은 종목코드로 연결하지 않는다 (지금 종목 마스터에 폐지 종목도 없다, #53)
3. 우선주 등 목록에 없는 종목: ISIN의 발행회사 부분(앞 3자리 다음 5자리)이 같은 연결된 종목의 회사로
   (예: 005930 KR7005930003 → 005935 KR7005931001, 둘 다 00593)
4. 결산월: 기업개황(company.json)의 acc_mt. 기본은 이번에 새로 들어온 회사만 (첫 실행은 profile=all)
5. 저장은 멱등: company는 고유번호 기준 upsert, stock.company_id는 바뀐 행만

작업: dart.company
  params: {"profile": "new" | "all" | "none"} 결산월을 받을 회사 (기본 new)
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import psycopg

from .jobqueue import DeferJob, JobContext, JobResult
from .jobs import register
from .sources.dart import CorpCode, DartClient

log = logging.getLogger(__name__)

JOB_TYPE = "dart.company"
EXAMPLES = 10


@dataclass(frozen=True)
class StockRow:
    id: int
    stock_code: str
    isin: str
    name: str
    delisted: bool
    company_id: int | None


def issuer_of(isin: str) -> str | None:
    """KRX ISIN(KR7 + 발행회사 5자리 + 종류 1자리 + ...)의 발행회사 부분."""
    return isin[3:8] if isin and len(isin) == 12 and isin.startswith("KR") else None


def match(stocks: Sequence[StockRow], corps: Sequence[CorpCode]) -> tuple[dict[int, CorpCode], list[StockRow]]:
    """종목 id → 회사. 연결하지 못한 상장 중 종목 목록도 돌려준다."""
    by_code = {c.stock_code: c for c in corps if c.stock_code}
    matched: dict[int, CorpCode] = {}
    by_issuer: dict[str, CorpCode] = {}
    active = [s for s in stocks if not s.delisted]
    for s in active:
        corp = by_code.get(s.stock_code)
        if corp:
            matched[s.id] = corp
            if (issuer := issuer_of(s.isin)) and issuer not in by_issuer:
                by_issuer[issuer] = corp
    for s in active:
        if s.id not in matched and (issuer := issuer_of(s.isin)) and issuer in by_issuer:
            matched[s.id] = by_issuer[issuer]
    unmatched = [s for s in active if s.id not in matched]
    return matched, unmatched


# ── DB ─────────────────────────────────────────────────

def load_stocks(conn: psycopg.Connection) -> list[StockRow]:
    with conn.cursor() as cur:
        cur.execute("SELECT id, stock_code, isin, name, delisted_date IS NOT NULL, company_id FROM stock ORDER BY id")
        return [StockRow(*r) for r in cur.fetchall()]


def upsert_companies(conn: psycopg.Connection, corps: Sequence[CorpCode]) -> dict[str, tuple[int, bool]]:
    """고유번호 → (company.id, 새로 들어왔는지). 회사명이 바뀌었으면 덮어쓴다 (현재 회사명)."""
    if not corps:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO company (corp_code, name, name_en)
            SELECT * FROM unnest(%s::varchar[], %s::varchar[], %s::varchar[])
            ON CONFLICT (corp_code) DO UPDATE SET
                name = EXCLUDED.name,
                name_en = COALESCE(EXCLUDED.name_en, company.name_en)
            RETURNING corp_code, id, (xmax = 0) AS inserted
            """,
            ([c.corp_code for c in corps], [c.corp_name for c in corps], [c.corp_eng_name for c in corps]),
        )
        return {code: (cid, inserted) for code, cid, inserted in cur.fetchall()}


def link_stocks(conn: psycopg.Connection, links: Sequence[tuple[int, int]]) -> int:
    """(stock.id, company.id). 바뀐 행만 갱신하고 그 수를 돌려준다."""
    if not links:
        return 0
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE stock AS s SET company_id = v.company_id
            FROM unnest(%s::int[], %s::int[]) AS v(stock_id, company_id)
            WHERE s.id = v.stock_id AND s.company_id IS DISTINCT FROM v.company_id
            """,
            ([s for s, _ in links], [c for _, c in links]),
        )
        return cur.rowcount


def save_profile(conn: psycopg.Connection, company_id: int, profile: dict[str, Any]) -> None:
    month = str(profile.get("acc_mt") or "").strip()
    name_en = (profile.get("corp_name_eng") or "").strip() or None
    with conn.cursor() as cur:
        # 영문명은 매번 받는 corpCode.xml 값이 우선, 없을 때만 기업개황 값으로 채운다
        cur.execute(
            """UPDATE company SET fiscal_month = COALESCE(%s, fiscal_month), name_en = COALESCE(name_en, %s)
               WHERE id = %s""",
            (int(month) if month.isdigit() and 1 <= int(month) <= 12 else None, name_en, company_id),
        )


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], DartClient] = lambda ctx: DartClient(  # noqa: E731
    ctx.redis, ctx.settings, backfill=ctx.backfill)


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    profile_mode = params.get("profile", "new")
    if profile_mode not in ("new", "all", "none"):
        raise ValueError(f"{JOB_TYPE}: profile은 new·all·none: {profile_mode}")
    client = client_factory(ctx)
    try:
        corps = client.corp_codes()
        stocks = load_stocks(ctx.conn)
        matched, unmatched = match(stocks, corps)

        used = {c.corp_code: c for c in matched.values()}
        ids = upsert_companies(ctx.conn, list(used.values()))
        changed = link_stocks(ctx.conn, [(sid, ids[c.corp_code][0]) for sid, c in matched.items()])

        targets = [code for code, (_, new) in ids.items() if profile_mode == "all" or (profile_mode == "new" and new)]
        profiled = 0
        for code in targets:
            try:
                profile = client.company(code)
                if profile:
                    save_profile(ctx.conn, ids[code][0], profile)
                    profiled += 1
            except DeferJob:
                raise   # 하루 예산 초과: 실패가 아니라 작업 전체를 다음 날로 (#135)
            except Exception as e:  # noqa: BLE001 - 회사 하나 실패는 기록하고 계속
                log.warning("DART 기업개황 실패 %s: %s", code, e, extra={"event": "target_failed",
                                                                     "error_code": type(e).__name__})
                ctx.record_failure(code, tr_id="company.json", error_code=type(e).__name__, error_message=str(e))
    finally:
        client.close()

    active = sum(not s.delisted for s in stocks)
    if unmatched:
        examples = ", ".join(f"{s.stock_code} {s.name}" for s in unmatched[:EXAMPLES])
        log.warning("회사를 찾지 못한 상장 종목 %d개. 예: %s", len(unmatched), examples,
                    extra={"event": "company_unmatched", "count": len(unmatched)})
    new_count = sum(new for _, new in ids.values())
    log.info("회사 매핑: DART 회사 %d개 중 %d개 사용 (새로 %d개), 상장 종목 %d개 중 %d개 연결 (바뀐 행 %d), "
             "결산월 %d개, 못 찾음 %d개", len(corps), len(used), new_count, active, len(matched), changed, profiled,
             len(unmatched), extra={"event": "company_summary", "total_count": active, "success_count": len(matched),
                                    "count": len(unmatched)})
    return JobResult(total_count=active, success_count=len(matched))
