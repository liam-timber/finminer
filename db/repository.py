from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import CollectRun, Stock
from .session import get_session, init_db


def _row_to_stock(market: str, row: dict) -> Stock:
    return Stock(
        market=market,
        shcode=str(row.get("shcode", "")).strip(),
        hname=str(row.get("hname", "")).strip(),
        expcode=str(row.get("expcode", "")).strip(),
        etfchk=str(row.get("etfchk", "")).strip(),
        nxt_chk=str(row.get("nxt_chk", "")).strip(),
        filler=str(row.get("filler", "")).strip(),
        updated_at=datetime.utcnow(),
    )


def save_stock_master(market: str, rows: list[dict]) -> int:
    """종목 마스터를 upsert 합니다. 저장 건수를 반환합니다."""
    init_db()
    saved = 0
    with get_session() as session:
        for row in rows:
            shcode = str(row.get("shcode", "")).strip()
            if not shcode:
                continue
            stock = session.get(Stock, (market, shcode))
            if stock is None:
                session.add(_row_to_stock(market, row))
            else:
                stock.hname = str(row.get("hname", "")).strip()
                stock.expcode = str(row.get("expcode", "")).strip()
                stock.etfchk = str(row.get("etfchk", "")).strip()
                stock.nxt_chk = str(row.get("nxt_chk", "")).strip()
                stock.filler = str(row.get("filler", "")).strip()
                stock.updated_at = datetime.utcnow()
            saved += 1
    return saved


def record_collect_run(
    *,
    gubun: str,
    market: str,
    row_count: int,
    elapsed_sec: float,
    success: bool,
    error: str | None = None,
    json_path: str | None = None,
) -> int:
    init_db()
    with get_session() as session:
        run = CollectRun(
            gubun=gubun,
            market=market,
            row_count=row_count,
            elapsed_sec=elapsed_sec,
            success=success,
            error=error,
            json_path=json_path,
        )
        session.add(run)
        session.flush()
        return run.id


def list_stocks(
    session: Session,
    *,
    market: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Stock]:
    stmt = select(Stock).order_by(Stock.shcode)
    if market:
        stmt = stmt.where(Stock.market == market)
    if q:
        stmt = stmt.where(Stock.hname.contains(q) | Stock.shcode.contains(q))
    stmt = stmt.limit(limit).offset(offset)
    return list(session.scalars(stmt).all())


def get_stock(session: Session, market: str, shcode: str) -> Stock | None:
    return session.get(Stock, (market, shcode))


def list_collect_runs(session: Session, *, limit: int = 20) -> list[CollectRun]:
    stmt = (
        select(CollectRun)
        .order_by(CollectRun.id.desc())
        .limit(limit)
    )
    return list(session.scalars(stmt).all())
