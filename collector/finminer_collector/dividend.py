"""배당 (#18). 공공데이터포털 금융위원회_주식배당정보(getDiviInfo_V2)를 dividend 테이블에 넣는다.

출처 (12/27 전체 조사, 71,682건, 1985~)
- 조건 없이 전체를 1만 건씩 받는다 (호출 8번). 기준일(basDt) 조건은 결과를 거르지 않아 매번 전체를 다시 받는다.
- 비상장 회사·폐지 종목도 있다. 우리 종목 마스터(stock.isin)에 있는 종목만 저장하고 나머지는 건수만 남긴다
  (상장 종목은 ISIN으로 빠짐없이 연결됨을 확인. 폐지 종목은 #53 때 다시 받는다).
- 사유 코드 stckDvdnRcd: 01 주식배당, 02 현금배당, 03 동시배당(현금+주식 → 두 행), 04 무배당(저장 안 함)

저장 규칙 (사용자 결정 12/27·12/28)
- 일반배당(stckGenrDvdnAmt)만. 차등배당(대주주·소액주주 차등, stckGrdnDvdnAmt)은 저장하지 않는다.
- 현금배당은 **실제 금액이 있는 행만**. 금액이 0이고 배당률만 있는 행(대부분 2001년 이전)은 건너뛴다:
  배당률은 그 당시 액면 대비인데 출처의 액면가(stckParPrc)는 지금 액면이라(삼성전자 옛 행도 100원),
  액면분할·병합한 종목은 금액을 잘못 계산하게 된다 (금액·배당률이 둘 다 있는 행의 16%가 지금 액면과 안 맞음).
  그 당시 액면을 되살려 채우는 일은 별도 이슈로 한다.
- 주식배당: dividend_per_share = 주당 교부 주식 수 = stckGenrDvdnRt / 100 (5 → 0.05주, 셀트리온 2024 확인).
- dividend_rate에는 출처의 배당률 원본을 그대로 둔다 (현금: stckGenrCashDvdnRt, 주식: stckGenrDvdnRt).
- 시가배당률(dividend_yield)·배당결정 공시(announced_date, disclosure_id)는 비워 둔다. 공시 시점(PIT)은 나중에
  공시 목록(#16)의 배당결정 공시와 연결해 채운다. 이 출처에는 공시 시점이 없다.

파생 값
- ex_dividend_date (#145): 결제가 T+2라 기준일 당일 또는 그 이전의 마지막 거래일(마지막 결제일)까지 결제가
  끝나야 배당을 받는다 → 배당락일 = 마지막 결제일의 직전 거래일 (trading_calendar, #12). 기준일이 거래일이면
  "기준일 직전 거래일"과 같고, 주말·휴장일이면 하루 앞당겨진다 (예: 2024-12-31 연말 휴장 → 12-27).
  달력 밖이면 NULL. 결제 주기가 달랐던 옛 시기에도 같은 규칙인지는 확인 필요.
- dividend_kind·fiscal_year는 출처에 없어 결산월(stckStacMd)과 기준일로 추정한다 (classify).
  배당 절차 개선(2023~) 뒤에는 결산배당 기준일이 이듬해 2~3월일 수 있다: 같은 종목의 다른 기준일을 보고 판단한다
  (late_annual_dates, #155). 여전히 추정이라 공시와 연결하면 바로잡는다.
  2023년 이후는 기준일을 자유롭게 정해(7~9월 중순 등) 월만으로는 중간·분기를 가를 수 없다: 한 사업연도에 결산을
  뺀 배당이 1번뿐이면 중간배당으로 본다 (single_interims, #192)

멱등: 매번 전체를 받아 uk_dividend로 upsert. 추정 규칙이 바뀌어 종류가 달라진 행은 같은 (종목, 기준일, 유형)의
이 출처 행을 먼저 지운다. 출처가 다른 행(source ≠ DATA_GO_KR)은 건드리지 않는다.

작업: datagokr.dividend  (params 없음)
"""

from __future__ import annotations

import bisect
import calendar
import logging
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from .jobqueue import JobContext, JobResult
from .jobs import register
from .sources.datagokr import DataGoKrClient

log = logging.getLogger(__name__)

JOB_TYPE = "datagokr.dividend"
SOURCE = "DATA_GO_KR"
STOCK_DIVIDEND, CASH_DIVIDEND, BOTH, NO_DIVIDEND = "01", "02", "03", "04"
REFORM_YEAR = 2023   # 배당 절차 개선: 배당액을 먼저 정하고 기준일을 그 뒤로 잡을 수 있게 됨
ZERO = Decimal(0)


@dataclass(frozen=True)
class Dividend:
    stock_id: int
    fiscal_year: int
    dividend_kind: str
    dividend_type: str
    record_date: date
    ex_dividend_date: date | None
    payment_date: date | None
    dividend_per_share: Decimal
    dividend_rate: Decimal | None


def _date(v: Any) -> date | None:
    s = str(v or "").strip()
    try:
        return datetime.strptime(s, "%Y%m%d").date() if len(s) == 8 else None
    except ValueError:
        return None


def _num(v: Any) -> Decimal:
    try:
        return Decimal(str(v).strip()) if str(v or "").strip() else ZERO
    except InvalidOperation:
        return ZERO


def _fiscal_month(v: Any) -> int:
    s = str(v or "").strip()
    return int(s) if s.isdigit() and 1 <= int(s) <= 12 else 12


def previous_fiscal_end(record: date, fiscal_month: int) -> date:
    """기준일 바로 전(당일 제외)의 결산일 (결산월 말일)."""
    year = record.year if record.month > fiscal_month else record.year - 1
    return date(year, fiscal_month, calendar.monthrange(year, fiscal_month)[1])


def _months_after(end: date, months: int) -> date:
    m = end.month - 1 + months
    y, m = end.year + m // 12, m % 12 + 1
    return date(y, m, calendar.monthrange(y, m)[1])


def late_annual_dates(dates_by_stock: dict[str, dict[date, int]]) -> set[tuple[str, date]]:
    """배당 절차 개선(2023~) 뒤 이듬해로 옮긴 결산배당 기준일 (#155). 종목 키 → {기준일: 결산월}.

    2023년 이후 기준일 R에 대해, 직전 결산일 E 다음 1~4개월 안이고, E 당일 기준 배당이 없으며(결산일에 배당하지 않음),
    그 기간 안에서 가장 이른 기준일이면 E 사업연도의 결산배당으로 본다. 월말이어도 (예: 포스코홀딩스 2/28).
    같은 기간의 그 다음 기준일(예: 3/31 1분기)은 그대로 분기배당.
    단, 결산 3개월 뒤 분기말(12월 결산의 3/31)은 1분기 배당일 수 있어, 같은 사업연도에 뒤이은 배당이 2번 이상이면
    (2·3분기가 있는 분기배당 회사) 결산배당으로 보지 않는다. 뒤이은 배당이 1번이면(3/31 + 중간 1번, 예: 포스코인터내셔널
    3/31·8/18, 롯데쇼핑 3/31·6/30) 3/31은 전년도 결산배당이다 (#192).
    """
    out: set[tuple[str, date]] = set()
    for key, dates in dates_by_stock.items():
        ordered = sorted(dates)
        for record in ordered:
            if record.year < REFORM_YEAR:
                continue
            end = previous_fiscal_end(record, dates[record])
            limit = _months_after(end, 4)
            if end in dates or record > limit:
                continue
            if record != min(d for d in ordered if end < d <= limit):
                continue
            quarter_end = _months_after(end, 3)
            if record == quarter_end and sum(record < d <= _months_after(end, 12) for d in ordered) >= 2:
                continue
            out.add((key, record))
    return out


def single_interims(kinds: dict[str, dict[date, tuple[str, int]]]) -> set[tuple[str, date]]:
    """2023년 이후 기준일 중 중간배당으로 볼 것 (#192). 종목 키 → {기준일: (종류, 사업연도)} (classify 결과).

    한 사업연도에 결산을 뺀 배당이 1번뿐이면 중간배당 (기준일이 6월이 아니어도, 예: SK 8월, 포스코인터내셔널 8/18).
    그 종목의 가장 최근 사업연도는 아직 다 나오지 않았을 수 있어 전년도 횟수도 본다 (분기배당 회사의 올해 1분기만
    있는 때를 중간으로 잘못 보지 않게).
    """
    out: set[tuple[str, date]] = set()
    for key, by_date in kinds.items():
        per_year: dict[int, list[date]] = {}
        for d, (kind, fy) in by_date.items():
            if kind != "ANNUAL":
                per_year.setdefault(fy, []).append(d)
        latest = max((fy for _, fy in by_date.values()), default=None)
        for fy, ds in per_year.items():
            count = len(ds)
            if fy == latest:
                count = max(count, len(per_year.get(fy - 1, [])))
            if count == 1 and ds[0].year >= REFORM_YEAR and by_date[ds[0]][0] != "INTERIM":
                out.add((key, ds[0]))
    return out


def classify(record: date, fiscal_month: int | None, *, late_annual: bool = False) -> tuple[str, int]:
    """(dividend_kind, fiscal_year). 결산 연도는 결산이 끝나는 해로 붙인다.

    - late_annual (late_annual_dates로 찾음): 직전 사업연도의 결산배당
    - gap = 기준일 월 - 결산월 (0~11). 0: 결산배당, 6: 중간배당, 그 밖 (3·9 등): 분기배당
    """
    fm = fiscal_month if fiscal_month and 1 <= fiscal_month <= 12 else 12
    if late_annual:
        return "ANNUAL", previous_fiscal_end(record, fm).year
    gap = (record.month - fm) % 12
    if gap == 0:
        return "ANNUAL", record.year
    fiscal_year = record.year if record.month <= fm else record.year + 1   # 기준일이 속한 사업연도의 결산 연도
    return ("INTERIM" if gap == 6 else "QUARTERLY"), fiscal_year


class TradingDays:
    """기준일 → 배당락일. 달력을 한 번 읽어 메모리에서 찾는다."""

    def __init__(self, open_days: Iterable[date]) -> None:
        self._days = sorted(open_days)

    @classmethod
    def load(cls, conn: psycopg.Connection) -> TradingDays:
        return cls(r[0] for r in conn.execute("SELECT trade_date FROM trading_calendar WHERE is_open").fetchall())

    def ex_dividend_date(self, record: date) -> date | None:
        """(기준일 이하 마지막 거래일)의 직전 거래일. 달력 범위 밖(마지막 날 이후, 앞에 거래일이 두 개 없음)이면 None."""
        if not self._days or record > self._days[-1]:
            return None
        settle = bisect.bisect_right(self._days, record) - 1   # 기준일 이하 마지막 거래일의 위치
        return self._days[settle - 1] if settle >= 1 else None


@dataclass
class Skipped:
    no_dividend: int = 0      # 무배당
    zero_amount: int = 0      # 현금배당인데 금액 0 (배당률만 있는 옛 행 등)
    zero_rate: int = 0        # 주식배당인데 배당률 0
    invalid: int = 0          # 기준일 없음·알 수 없는 사유 코드
    unmatched_rows: int = 0   # 우리 종목에 없는 ISIN (비상장·폐지)
    unmatched_isins: int = 0
    duplicate: int = 0        # 같은 (종목, 기준일, 종류, 유형)이 두 번

    def total(self) -> int:
        return self.no_dividend + self.zero_amount + self.zero_rate + self.invalid + self.unmatched_rows + self.duplicate


def to_dividends(items: Iterable[dict[str, Any]], stocks: dict[str, int],
                 days: TradingDays) -> tuple[list[Dividend], Skipped]:
    items = list(items)
    paid: dict[str, dict[date, int]] = {}
    for item in items:   # 같은 종목의 배당 기준일을 먼저 모아 늦은 결산배당을 찾는다 (#155)
        record = _date(item.get("dvdnBasDt"))
        if record and str(item.get("stckDvdnRcd") or "").strip() in (STOCK_DIVIDEND, CASH_DIVIDEND, BOTH):
            paid.setdefault(str(item.get("isinCd") or "").strip(), {})[record] = _fiscal_month(item.get("stckStacMd"))
    late = late_annual_dates(paid)
    kinds = {isin: {d: classify(d, fm, late_annual=(isin, d) in late) for d, fm in dates.items()}
             for isin, dates in paid.items()}
    interims = single_interims(kinds)

    out: dict[tuple, Dividend] = {}
    skipped = Skipped()
    unmatched: set[str] = set()
    for item in items:
        code = str(item.get("stckDvdnRcd") or "").strip()
        if code == NO_DIVIDEND:
            skipped.no_dividend += 1
            continue
        record = _date(item.get("dvdnBasDt"))
        if record is None or code not in (STOCK_DIVIDEND, CASH_DIVIDEND, BOTH):
            skipped.invalid += 1
            continue
        isin = str(item.get("isinCd") or "").strip()
        stock_id = stocks.get(isin)
        if stock_id is None:
            skipped.unmatched_rows += 1
            unmatched.add(isin)
            continue
        kind, fiscal_year = classify(record, _fiscal_month(item.get("stckStacMd")), late_annual=(isin, record) in late)
        if (isin, record) in interims:
            kind = "INTERIM"
        ex_date = days.ex_dividend_date(record)

        parts = []
        if code in (CASH_DIVIDEND, BOTH):
            amount = _num(item.get("stckGenrDvdnAmt"))
            if amount > 0:
                parts.append(("CASH", amount, _num(item.get("stckGenrCashDvdnRt")) or None,
                              _date(item.get("cashDvdnPayDt"))))
            else:
                skipped.zero_amount += 1
        if code in (STOCK_DIVIDEND, BOTH):
            rate = _num(item.get("stckGenrDvdnRt"))
            if rate > 0:
                parts.append(("STOCK", rate / 100, rate, _date(item.get("stckHndvDt"))))
            else:
                skipped.zero_rate += 1
        for dtype, per_share, rate, paid in parts:
            key = (stock_id, record, kind, dtype)
            if key in out:
                skipped.duplicate += 1
            out[key] = Dividend(stock_id, fiscal_year, kind, dtype, record, ex_date, paid, per_share, rate)
    skipped.unmatched_isins = len(unmatched)
    return list(out.values()), skipped


# ── DB ─────────────────────────────────────────────────

def load_stocks(conn: psycopg.Connection) -> dict[str, int]:
    """ISIN → stock.id. ISIN이 같은 행이 여럿이면(유일 제약 없음) 상장 중인 종목, 그다음 최근 id."""
    rows = conn.execute("SELECT isin, id FROM stock ORDER BY (delisted_date IS NULL), id").fetchall()
    return {isin: sid for isin, sid in rows}


def save(conn: psycopg.Connection, rows: Sequence[Dividend]) -> tuple[int, int]:
    """(새로 넣거나 바뀐 행, 종류가 바뀌어 지운 행)."""
    if not rows:
        return 0, 0
    cols = ["stock_id", "fiscal_year", "dividend_kind", "dividend_type", "record_date", "ex_dividend_date",
            "payment_date", "dividend_per_share", "dividend_rate"]
    values = tuple([getattr(r, c) for r in rows] for c in cols)
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM dividend d
            USING unnest(%s::int[], %s::date[], %s::varchar[], %s::varchar[]) AS v(stock_id, record_date, dtype, kind)
            WHERE d.stock_id = v.stock_id AND d.record_date = v.record_date AND d.dividend_type = v.dtype
              AND d.dividend_kind <> v.kind AND d.source = %s
            """,
            ([r.stock_id for r in rows], [r.record_date for r in rows], [r.dividend_type for r in rows],
             [r.dividend_kind for r in rows], SOURCE),
        )
        removed = cur.rowcount
        cur.execute(
            f"""
            INSERT INTO dividend ({", ".join(cols)}, source)
            SELECT *, %s FROM unnest(%s::int[], %s::smallint[], %s::varchar[], %s::varchar[], %s::date[], %s::date[],
                                     %s::date[], %s::numeric[], %s::numeric[])
            ON CONFLICT ON CONSTRAINT uk_dividend DO UPDATE SET
                fiscal_year = EXCLUDED.fiscal_year, ex_dividend_date = EXCLUDED.ex_dividend_date,
                payment_date = EXCLUDED.payment_date, dividend_per_share = EXCLUDED.dividend_per_share,
                dividend_rate = EXCLUDED.dividend_rate
            WHERE dividend.source = EXCLUDED.source
              AND (dividend.fiscal_year, dividend.ex_dividend_date, dividend.payment_date, dividend.dividend_per_share,
                   dividend.dividend_rate)
                  IS DISTINCT FROM (EXCLUDED.fiscal_year, EXCLUDED.ex_dividend_date, EXCLUDED.payment_date,
                                    EXCLUDED.dividend_per_share, EXCLUDED.dividend_rate)
            """,
            (SOURCE, *values),
        )
        return cur.rowcount, removed


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], DataGoKrClient] = lambda ctx: DataGoKrClient(ctx.redis, ctx.settings)  # noqa: E731


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    stocks = load_stocks(ctx.conn)
    if not stocks:
        raise RuntimeError(f"{JOB_TYPE}: stock이 비어 있습니다 (ls.stock_master 먼저)")
    days = TradingDays.load(ctx.conn)
    client = client_factory(ctx)
    try:
        items = client.dividends()
    finally:
        client.close()
    rows, skipped = to_dividends(items, stocks, days)
    changed, removed = save(ctx.conn, rows)
    by_type = Counter(r.dividend_type for r in rows)
    first = min((r.record_date for r in rows), default=None)
    last = max((r.record_date for r in rows), default=None)
    log.info("배당: 받은 %d건 → 저장 대상 %d행 (현금 %d, 주식 %d), 바뀐 행 %d, 종류가 바뀌어 지운 행 %d. "
             "건너뜀: 무배당 %d, 현금 금액 0 %d, 주식 배당률 0 %d, 우리 종목 아님 %d행(ISIN %d개), 잘못된 행 %d, 중복 %d",
             len(items), len(rows), by_type["CASH"], by_type["STOCK"], changed, removed, skipped.no_dividend,
             skipped.zero_amount, skipped.zero_rate, skipped.unmatched_rows, skipped.unmatched_isins,
             skipped.invalid, skipped.duplicate,
             extra={"event": "dividend_summary", "total_count": len(items), "success_count": len(rows),
                    "count": changed, "ignored_count": skipped.total(), "mismatch_count": skipped.unmatched_rows,
                    "first_date": first.isoformat() if first else None,
                    "last_date": last.isoformat() if last else None})
    return JobResult(total_count=len(items), success_count=len(rows))
