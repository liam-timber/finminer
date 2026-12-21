"""종목 마스터 수집 (LS t9945 → stock, stock_history, #13).

t9945는 "지금 상장된 종목" 목록만 준다 (종목명, 단축코드, ISIN, ETF 여부). 상장일·폐지일·업종은 없다.
그래서 매일 받아서 어제까지의 DB와 비교해 변화를 기록한다.

- 신규: stock에 넣고 stock_history를 연다 (valid_from = 처음 본 날. 실제 상장일은 listed_date로 따로 채운다)
- 종목명·시장 변경: stock을 고치기 전에 stock_history의 현재 행을 닫고(valid_to = 바뀐 날) 새 행을 연다
- 목록에서 빠짐: 상장폐지로 보고 delisted_date = 그날 (추정). 삭제하지 않는다 (생존자 편향 방지)
- 같은 코드인데 ISIN이 다름: 옛 종목이 폐지되고 코드가 다른 종목에 재사용된 것. 옛 행은 폐지, 새 행 추가

안전장치 (잘못된 응답 하나로 DB가 망가지지 않게):
- 시장별로 받은 종목 수가 DB의 상장 중 종목 수의 90% 미만이면 아무것도 바꾸지 않고 실패한다 (일괄 폐지 방지)
- 자동 폐지 후 7일 안에 같은 ISIN으로 다시 나타나면 폐지를 되돌린다 (일시 누락 복구)

제외: ETF(etfchk=1), ETN(ISIN KRG...), X클래스(상장 공모펀드). 펀드·파생결합증권이라 종목 마스터에 넣지 않는다.

작업: ls.stock_master  (params 없음, target_date = 기준일. 없으면 오늘)
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from .jobqueue import JobContext, JobResult
from .jobs import register
from .sources.ls import LsClient

log = logging.getLogger(__name__)

TR_CD = "t9945"
SOURCE = "LS"
JOB_TYPE = "ls.stock_master"
MARKETS: dict[str, str] = {"1": "KOSPI", "2": "KOSDAQ"}

MIN_COUNT_RATIO = 0.9       # 받은 수 / DB 상장 중 수가 이보다 작으면 중단
GUARD_MIN_ACTIVE = 100      # DB에 이만큼은 있어야 비율 검사 (첫 수집 제외)
REVIVE_WITHIN_DAYS = 7
AUTO_DELIST_REASON = "LS t9945 목록에서 빠짐 (폐지일 추정, 확인 필요)"

# 이름·코드로 구분이 안 되는 예외. 인프라 투융자회사 (상장 펀드지만 주식처럼 거래)
OTHER_TYPE_CODES: frozenset[str] = frozenset({"088980", "415640"})  # 맥쿼리인프라, KB발해인프라

_SPAC = re.compile(r"스팩(\d+호)?$|기업인수목적")
_REIT = re.compile(r"리츠$|리츠코크렙$")
_X_CLASS = re.compile(r"X클래스$")


@dataclass(frozen=True)
class MasterItem:
    stock_code: str
    isin: str
    name: str
    market: str
    stock_type: str


def classify(row: dict[str, Any]) -> str | None:
    """t9945 한 행의 종목 유형. 종목 마스터에서 빼는 상품이면 None."""
    code, isin, name = row["shcode"].strip(), row["expcode"].strip(), row["hname"].strip()
    if row.get("etfchk") == "1" or isin.startswith("KRG") or _X_CLASS.search(name):
        return None
    if code in OTHER_TYPE_CODES:
        return "OTHER"
    if _SPAC.search(name):
        return "SPAC"
    if _REIT.search(name):
        return "REIT"
    if code[-1] != "0":  # 우선주는 단축코드 끝자리가 0이 아님 (5, 7, 9, K, L ...)
        return "PREFERRED"
    return "COMMON"


def parse_out_block(rows: Sequence[dict[str, Any]], market: str) -> list[MasterItem]:
    items = []
    for row in rows:
        stock_type = classify(row)
        if stock_type is None:
            continue
        items.append(MasterItem(row["shcode"].strip(), row["expcode"].strip(), row["hname"].strip(), market, stock_type))
    return items


def fetch(client: LsClient) -> dict[str, list[MasterItem]]:
    """시장별 현재 상장 종목."""
    result = {}
    for gubun, market in MARKETS.items():
        response = client.call(TR_CD, {"t9945InBlock": {"gubun": gubun}})
        result[market] = parse_out_block(response.body.get("t9945OutBlock") or [], market)
    return result


# ── DB 반영 ─────────────────────────────────────────────

class MasterGuardError(RuntimeError):
    """받은 종목 수가 너무 적어 반영하지 않음."""


@dataclass
class ApplySummary:
    inserted: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)    # 종목명·시장 변경 (이력 남김)
    updated: list[str] = field(default_factory=list)    # ISIN·유형만 바뀜 (이력 없음)
    delisted: list[str] = field(default_factory=list)
    revived: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (f"신규 {len(self.inserted)}, 변경 {len(self.changed)}, 갱신 {len(self.updated)}, "
                f"폐지 {len(self.delisted)}, 복구 {len(self.revived)}")


@dataclass
class _Row:
    id: int
    stock_code: str
    isin: str
    name: str
    market: str
    stock_type: str
    delisted_date: date | None = None


def _load(conn: psycopg.Connection, as_of: date) -> tuple[dict[str, _Row], dict[str, _Row]]:
    """상장 중 종목과, 최근 자동 폐지돼 되돌릴 수 있는 종목을 한 번에 읽는다 (행마다 SELECT 안 함)."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, stock_code, isin, name, market, stock_type FROM stock WHERE delisted_date IS NULL")
        active = {r[1]: _Row(*r) for r in cur.fetchall()}
        cur.execute(
            """
            SELECT DISTINCT ON (stock_code) id, stock_code, isin, name, market, stock_type, delisted_date
            FROM stock
            WHERE delisted_date IS NOT NULL AND delisting_reason = %s AND delisted_date >= %s
            ORDER BY stock_code, delisted_date DESC
            """,
            (AUTO_DELIST_REASON, as_of - timedelta(days=REVIVE_WITHIN_DAYS)),
        )
        revivable = {r[1]: _Row(*r) for r in cur.fetchall()}
    return active, revivable


def _check_counts(incoming: dict[str, list[MasterItem]], active: dict[str, _Row]) -> None:
    for market, items in incoming.items():
        in_db = sum(1 for r in active.values() if r.market == market)
        if in_db >= GUARD_MIN_ACTIVE and len(items) < in_db * MIN_COUNT_RATIO:
            raise MasterGuardError(
                f"{market}: 받은 종목 {len(items)}개가 DB 상장 중 {in_db}개의 {MIN_COUNT_RATIO:.0%} 미만. "
                "일괄 폐지를 막기 위해 반영하지 않음 (응답 확인 필요)")


def apply(conn: psycopg.Connection, incoming: dict[str, list[MasterItem]], as_of: date) -> ApplySummary:
    """받은 목록을 DB에 반영한다. 같은 날 다시 돌려도 결과가 같다 (멱등)."""
    items = {item.stock_code: item for market_items in incoming.values() for item in market_items}
    if len(items) != sum(len(v) for v in incoming.values()):
        raise MasterGuardError("같은 종목코드가 두 시장에 동시에 있음 (응답 확인 필요)")

    active, revivable = _load(conn, as_of)
    _check_counts(incoming, active)
    summary = ApplySummary()

    to_delist: list[_Row] = []
    to_revive: list[_Row] = []
    to_insert: list[MasterItem] = []
    to_update: list[tuple[_Row, MasterItem]] = []   # 현재 행을 새 값으로

    for code, row in active.items():
        item = items.get(code)
        if item is None or item.isin != row.isin:   # 목록에서 빠짐, 또는 코드가 다른 종목에 재사용됨
            to_delist.append(row)
    delisted_codes = {r.stock_code for r in to_delist}

    for code, item in items.items():
        row = active.get(code)
        if row is not None and code not in delisted_codes:
            to_update.append((row, item))
            continue
        old = revivable.get(code)
        if old is not None and old.isin == item.isin and code not in active:
            to_revive.append(old)
            to_update.append((old, item))
        else:
            to_insert.append(item)

    with conn.cursor() as cur:
        # 1) 폐지 (코드를 비워야 재사용 종목을 넣을 수 있다: uk_stock_code_active)
        if to_delist:
            ids = [r.id for r in to_delist]
            cur.execute("UPDATE stock SET delisted_date = %s, delisting_reason = %s WHERE id = ANY(%s)",
                        (as_of, AUTO_DELIST_REASON, ids))
            cur.execute("UPDATE stock_history SET valid_to = %s WHERE stock_id = ANY(%s) AND valid_to IS NULL",
                        (as_of, ids))
            summary.delisted = sorted(r.stock_code for r in to_delist)

        # 2) 일시 누락 복구: 폐지를 되돌리고 닫았던 이력을 다시 연다
        for row in to_revive:
            cur.execute("UPDATE stock SET delisted_date = NULL, delisting_reason = NULL WHERE id = %s", (row.id,))
            cur.execute(
                """UPDATE stock_history SET valid_to = NULL
                   WHERE id = (SELECT id FROM stock_history WHERE stock_id = %s ORDER BY valid_from DESC LIMIT 1)""",
                (row.id,))
            summary.revived.append(row.stock_code)

        # 3) 변경
        history_changes: list[tuple[int, MasterItem]] = []
        quiet_updates = []
        for row, item in to_update:
            if (row.name, row.market) != (item.name, item.market):
                history_changes.append((row.id, item))
                summary.changed.append(item.stock_code)
            elif (row.isin, row.stock_type) != (item.isin, item.stock_type):
                summary.updated.append(item.stock_code)
            else:
                continue
            quiet_updates.append((item.isin, item.name, item.market, item.stock_type, row.id))
        if quiet_updates:
            cur.executemany("UPDATE stock SET isin = %s, name = %s, market = %s, stock_type = %s WHERE id = %s",
                            quiet_updates)
        for stock_id, item in history_changes:
            _open_history(cur, stock_id, item, as_of)

        # 4) 신규
        if to_insert:
            cur.executemany(
                """INSERT INTO stock (stock_code, isin, name, market, stock_type, source)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [(i.stock_code, i.isin, i.name, i.market, i.stock_type, SOURCE) for i in to_insert])
            cur.execute("SELECT stock_code, id FROM stock WHERE delisted_date IS NULL AND stock_code = ANY(%s)",
                        ([i.stock_code for i in to_insert],))
            new_ids = dict(cur.fetchall())
            cur.executemany(
                "INSERT INTO stock_history (stock_id, valid_from, name, market) VALUES (%s, %s, %s, %s)",
                [(new_ids[i.stock_code], as_of, i.name, i.market) for i in to_insert])
            summary.inserted = sorted(i.stock_code for i in to_insert)

    summary.changed.sort()
    summary.updated.sort()
    return summary


def _open_history(cur: psycopg.Cursor, stock_id: int, item: MasterItem, as_of: date) -> None:
    """현재 이력 행을 닫고 새 값으로 연다. 같은 날 이미 열린 행이면 그 행을 고친다."""
    cur.execute("SELECT id, valid_from FROM stock_history WHERE stock_id = %s AND valid_to IS NULL", (stock_id,))
    current = cur.fetchone()
    if current is not None and current[1] == as_of:
        cur.execute("UPDATE stock_history SET name = %s, market = %s WHERE id = %s", (item.name, item.market, current[0]))
        return
    if current is not None:
        cur.execute("UPDATE stock_history SET valid_to = %s WHERE id = %s", (as_of, current[0]))
    cur.execute("INSERT INTO stock_history (stock_id, valid_from, name, market) VALUES (%s, %s, %s, %s)",
                (stock_id, as_of, item.name, item.market))


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], LsClient] = lambda ctx: LsClient(ctx.redis, ctx.settings)  # noqa: E731


def _today_kst() -> date:
    return datetime.now(ZoneInfo("Asia/Seoul")).date()


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    as_of = ctx.job.target_date_value or _today_kst()
    client = client_factory(ctx)
    try:
        incoming = fetch(client)
    finally:
        client.close()
    summary = apply(ctx.conn, incoming, as_of)
    log.info("종목 마스터 %s: %s", as_of, summary)
    for label, codes in (("신규", summary.inserted), ("변경", summary.changed),
                         ("폐지", summary.delisted), ("복구", summary.revived)):
        if codes and len(codes) <= 50:
            log.info("  %s: %s", label, ", ".join(codes))
    total = sum(len(v) for v in incoming.values())
    return JobResult(total_count=total, success_count=total)
