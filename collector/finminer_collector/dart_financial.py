"""DART 재무제표 (#17). fnlttSinglAcntAll → financial_report(버전) · fs_account(계정 사전) · financial_item(금액).

API 사실 (12/29 실호출)
- 2015 사업연도부터 제공 (2013·2014 = 013)
- **정정공시는 최종본만** 준다 (응답 rcept_no = 정정본). 과거 원본 숫자는 받을 수 없다
- 분기 손익은 3개월(thstrm_amount)과 누적(thstrm_add_amount)을 둘 다 준다

설계 (#17 결정)
- 호출 대상은 공시 목록(#16)에 실제로 있는 정기보고서(사업·반기·분기)만. 보고서 = (회사, 종류, 기간 YYYY.MM),
  원본과 정정본은 같은 보고서의 버전이다
- 이미 그 보고서의 **최신 버전**(가장 늦은 접수번호)을 저장했으면 부르지 않는다 → 백필을 다시 넣어도 헛호출 없음
- 연결(CFS) 먼저, 없으면(013) 별도(OFS). 자본변동표(SCE)는 저장하지 않는다
- PIT (A, 보수적): available_date = 응답 rcept_no 공시의 available_date (정정본이면 정정일).
  first_available_date = 그 보고서 원본 공시의 available_date. 매일 수집부터는 원본·정정본이 따로 버전으로 쌓인다
- is_latest: 같은 (회사, 연도, 보고서, 연결 구분) 중 접수번호가 가장 늦은 버전만 true
- 금액은 받은 그대로 (amount = thstrm_amount, cumulative_amount = thstrm_add_amount). 4분기 3개월치·표준화는 #30

결산월이 12월이 아닌 회사: 보고서 종류는 결산월 기준으로 정하고(결산월 + 3개월 = 1분기), DART bsns_year는
기간이 속한 사업연도의 종료 연도로 먼저 부르고 없으면 전년으로 다시 부른다 (확인 필요).

작업: dart.financial
  - 회사별 (백필): {"corp_codes": [...], "from": "2015-01-01", "to": ...}  기간 종료가 from 이후인 보고서
  - 매일: target_date + {"lookback_days": 7} 또는 {"from", "to"}  그 기간에 접수된 정기보고서(원본·정정본)의 회사·보고서
"""

from __future__ import annotations

import calendar
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from . import dart_disclosure  # 모듈로 가져온다: dart_disclosure → jobs → 이 모듈 순서로 import될 때 순환을 피함
from .jobqueue import DeferJob, JobContext, JobResult
from .jobparams import resolve_range
from .jobs import register
from .sources.dart import DartClient

log = logging.getLogger(__name__)

JOB_TYPE = "dart.financial"
SOURCE = "DART"
FIRST_YEAR = 2015                 # DART 재무 API 제공 시작 사업연도 (실측)
DART_REPORT_CODES = {"Q1": "11013", "H1": "11012", "Q3": "11014", "ANNUAL": "11011"}
STATEMENTS = ("BS", "IS", "CIS", "CF")   # SCE(자본변동표)는 저장하지 않는다 (#17 결정)
FS_ORDER = ("CFS", "OFS")                 # 연결 먼저, 없으면 별도
REPORT_NAME = re.compile(r"^(사업보고서|반기보고서|분기보고서)\s*\((\d{4})\.(\d{2})\)")


@dataclass(frozen=True)
class Version:
    disclosure_id: int
    rcept_no: str
    available_date: date


@dataclass(frozen=True)
class Report:
    """공시 목록에서 찾은 보고서 하나 (원본·정정본 버전 묶음)."""
    company_id: int
    corp_code: str
    report_code: str          # Q1·H1·Q3·ANNUAL
    period_end: date
    fiscal_year: int          # 그 기간이 속한 사업연도의 종료 연도
    fiscal_month: int         # 결산월
    versions: tuple[Version, ...]   # 접수번호 순

    @property
    def latest(self) -> Version:
        return self.versions[-1]

    @property
    def first_available(self) -> date:
        return min(v.available_date for v in self.versions)


def parse_report_name(name: str, fiscal_month: int) -> tuple[str, date, int] | None:
    """'[기재정정]분기보고서 (2024.09)' → (Q3, 2024-09-30, 2024). 정기보고서가 아니면 None."""
    m = REPORT_NAME.match(dart_disclosure.CORRECTION_PREFIX.sub("", name).strip())
    if not m:
        return None
    kind, year, month = m.group(1), int(m.group(2)), int(m.group(3))
    period_end = date(year, month, calendar.monthrange(year, month)[1])
    fiscal_year = year if month <= fiscal_month else year + 1
    if kind == "사업보고서":
        code = "ANNUAL"
    elif kind == "반기보고서":
        code = "H1"
    else:
        code = "Q1" if month == (fiscal_month + 3 - 1) % 12 + 1 else "Q3"
    return code, period_end, fiscal_year


def group_reports(rows: Iterable[tuple]) -> list[Report]:
    """(disclosure.id, rcept_no, report_name, available_date, company_id, corp_code, fiscal_month) → 보고서 목록."""
    groups: dict[tuple, list[Version]] = {}
    meta: dict[tuple, tuple] = {}
    for did, rcept_no, name, available, company_id, corp_code, fiscal_month in rows:
        parsed = parse_report_name(name or "", fiscal_month or 12)
        if parsed is None:
            continue
        code, period_end, fiscal_year = parsed
        key = (company_id, code, period_end)
        groups.setdefault(key, []).append(Version(did, rcept_no, available))
        meta[key] = (corp_code, fiscal_year, fiscal_month or 12)
    out = []
    for (company_id, code, period_end), versions in groups.items():
        corp_code, fiscal_year, fiscal_month = meta[(company_id, code, period_end)]
        out.append(Report(company_id, corp_code, code, period_end, fiscal_year, fiscal_month,
                          tuple(sorted(versions, key=lambda v: v.rcept_no))))
    return sorted(out, key=lambda r: (r.corp_code, r.period_end, r.report_code))


def _amount(v: Any) -> Decimal | None:
    s = str(v or "").replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


# ── DB ─────────────────────────────────────────────────

REPORT_QUERY = """
    SELECT d.id, d.rcept_no, d.report_name, d.available_date, c.id, c.corp_code, c.fiscal_month
    FROM disclosure d JOIN company c ON c.id = d.company_id
    WHERE d.category = 'PERIODIC' AND {where}
"""


def load_reports(conn: psycopg.Connection, *, corp_codes: Sequence[str] | None = None,
                 received: tuple[date, date] | None = None, since: date | None = None) -> list[Report]:
    """corp_codes: 그 회사의 모든 정기보고서. received: 그 기간에 접수된 정기보고서가 있는 (회사, 보고서)의 모든 버전."""
    if corp_codes is not None:
        rows = conn.execute(REPORT_QUERY.format(where="c.corp_code = ANY(%s)"), (list(corp_codes),)).fetchall()
    else:
        rows = conn.execute(REPORT_QUERY.format(where="""d.company_id IN (
            SELECT company_id FROM disclosure WHERE category = 'PERIODIC' AND rcept_date BETWEEN %s AND %s)"""),
            received).fetchall()
    reports = group_reports(rows)
    if received is not None:   # 매일: 그 기간에 새 버전이 접수된 보고서만
        new_rcepts = {r for (r,) in conn.execute(
            "SELECT rcept_no FROM disclosure WHERE category = 'PERIODIC' AND rcept_date BETWEEN %s AND %s",
            received).fetchall()}
        reports = [r for r in reports if any(v.rcept_no in new_rcepts for v in r.versions)]
    since = since or date(FIRST_YEAR, 1, 1)
    return [r for r in reports if r.period_end >= since]


def stored_disclosures(conn: psycopg.Connection, company_ids: Iterable[int]) -> set[int]:
    return {d for (d,) in conn.execute("SELECT disclosure_id FROM financial_report WHERE company_id = ANY(%s)",
                                       (list(set(company_ids)),)).fetchall()}


def save(conn: psycopg.Connection, report: Report, version: Version, fs_div: str,
         rows: Sequence[dict[str, Any]]) -> tuple[int, int]:
    """(저장한 항목 수, 같은 계정이 겹쳐 버린 수). 보고서 버전 행 + 계정 사전 + 금액, 그리고 is_latest 정리."""
    items: dict[tuple, dict[str, Any]] = {}
    dup = 0
    for r in rows:
        st = (r.get("sj_div") or "").strip()
        if st not in STATEMENTS:
            continue
        key = (st, (r.get("account_id") or "").strip()[:200], (r.get("account_nm") or "").strip()[:200])
        if key in items:
            dup += 1
            continue
        items[key] = r
    currency = next((str(r.get("currency")).strip()[:3] for r in rows if r.get("currency")), "KRW") or "KRW"
    with conn.cursor() as cur:
        keys = list(items)
        account_ids: dict[tuple, int] = {}
        if keys:
            cur.execute(
                """INSERT INTO fs_account (statement_type, account_id, account_name)
                   SELECT * FROM unnest(%s::varchar[], %s::varchar[], %s::varchar[])
                   ON CONFLICT (statement_type, account_id, account_name) DO NOTHING""",
                ([k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys]))
            cur.execute(
                """SELECT statement_type, account_id, account_name, id FROM fs_account
                   WHERE (statement_type, account_id, account_name) IN
                         (SELECT * FROM unnest(%s::varchar[], %s::varchar[], %s::varchar[]))""",
                ([k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys]))
            account_ids = {(a, b, c): i for a, b, c, i in cur.fetchall()}
        cur.execute(
            """INSERT INTO financial_report (company_id, fiscal_year, report_code, fs_div, period_end, disclosure_id,
                                             available_date, first_available_date, is_latest, currency, source)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, false, %s, %s)
               ON CONFLICT (company_id, fiscal_year, report_code, fs_div, disclosure_id) DO UPDATE SET
                   period_end = EXCLUDED.period_end, available_date = EXCLUDED.available_date,
                   first_available_date = EXCLUDED.first_available_date, currency = EXCLUDED.currency,
                   collected_at = now()
               RETURNING id""",
            (report.company_id, report.fiscal_year, report.report_code, fs_div, report.period_end,
             version.disclosure_id, version.available_date, min(report.first_available, version.available_date),
             currency, SOURCE))
        report_id = cur.fetchone()[0]
        cur.execute("DELETE FROM financial_item WHERE financial_report_id = %s", (report_id,))
        if items:
            cur.execute(
                """INSERT INTO financial_item (financial_report_id, fs_account_id, amount, cumulative_amount, ord)
                   SELECT %s, * FROM unnest(%s::int[], %s::numeric[], %s::numeric[], %s::int[])""",
                (report_id, [account_ids[k] for k in keys], [_amount(items[k].get("thstrm_amount")) for k in keys],
                 [_amount(items[k].get("thstrm_add_amount")) for k in keys],
                 [int(items[k]["ord"]) if str(items[k].get("ord") or "").isdigit() else None for k in keys]))
        # 같은 (회사, 연도, 보고서, 연결 구분) 중 접수번호가 가장 늦은 버전만 is_latest
        cur.execute(
            """UPDATE financial_report f SET is_latest = (d.rcept_no = m.max_rcept)
               FROM disclosure d,
                    (SELECT max(d2.rcept_no) AS max_rcept FROM financial_report f2 JOIN disclosure d2 ON d2.id = f2.disclosure_id
                     WHERE f2.company_id = %(c)s AND f2.fiscal_year = %(y)s AND f2.report_code = %(r)s AND f2.fs_div = %(f)s) m
               WHERE d.id = f.disclosure_id AND f.company_id = %(c)s AND f.fiscal_year = %(y)s
                 AND f.report_code = %(r)s AND f.fs_div = %(f)s""",
            {"c": report.company_id, "y": report.fiscal_year, "r": report.report_code, "f": fs_div})
    return len(items), dup


def fetch(client: DartClient, report: Report) -> tuple[str, list[dict[str, Any]]] | None:
    """(연결 구분, 행). 연결 먼저, 없으면 별도. 결산월이 12월이 아니면 bsns_year를 전년으로도 시도."""
    years = [report.fiscal_year] if report.fiscal_month == 12 else [report.fiscal_year, report.fiscal_year - 1]
    for fs_div in FS_ORDER:
        for year in years:
            rows = client.financial_statements(report.corp_code, year, DART_REPORT_CODES[report.report_code], fs_div)
            if rows:
                return fs_div, rows
    return None


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], DartClient] = lambda ctx: DartClient(  # noqa: E731
    ctx.redis, ctx.settings, backfill=ctx.backfill)


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    corp_codes: list[str] = params.get("corp_codes") or []
    if corp_codes:
        since = date.fromisoformat(params["from"]) if params.get("from") else None
        reports = load_reports(ctx.conn, corp_codes=corp_codes, since=since)
    else:
        start, end = resolve_range(params, ctx.job.target_date_value or date.today(), JOB_TYPE)
        reports = load_reports(ctx.conn, received=(start, end))
    done = stored_disclosures(ctx.conn, (r.company_id for r in reports))
    todo = [r for r in reports if r.latest.disclosure_id not in done]
    by_rcept: dict[str, Version] = {v.rcept_no: v for r in reports for v in r.versions}

    client = client_factory(ctx)
    saved = items_total = dups = no_data = unknown_rcept = 0
    by_fs = {"CFS": 0, "OFS": 0}
    failed_corps: set[str] = set()
    try:
        for report in todo:
            key = f"{report.corp_code}:{report.report_code}:{report.period_end:%Y%m}"
            try:
                got = fetch(client, report)
                if got is None:
                    no_data += 1
                    continue
                fs_div, rows = got
                rcept = next((r.get("rcept_no") for r in rows if r.get("rcept_no")), report.latest.rcept_no)
                version = by_rcept.get(rcept)
                if version is None:   # 응답 접수번호가 아직 공시 목록에 없음 (다음 공시 수집 뒤 다시)
                    unknown_rcept += 1
                    log.warning("재무 %s: 응답 접수번호 %s가 공시 목록에 없어 다음에 다시", key, rcept,
                                extra={"event": "financial_unknown_rcept"})
                    continue
                n, d = save(ctx.conn, report, version, fs_div, rows)
                ctx.checkpoint()
                saved += 1
                items_total += n
                dups += d
                by_fs[fs_div] += 1
            except DeferJob:
                raise   # DART 예산·차단: 저장한 보고서는 남고 작업은 미룸 (#135, #137)
            except Exception as e:  # noqa: BLE001 - 보고서 하나 실패는 기록하고 다음으로
                ctx.discard()
                log.warning("재무 %s 실패: %s", key, e, extra={"event": "target_failed", "error_code": type(e).__name__})
                # 실패 키는 회사 고유번호 (재수집이 그 회사만 다시 넣는다, #183). 보고서는 메시지에
                failed_corps.add(report.corp_code)
                ctx.record_failure(report.corp_code, tr_id="fnlttSinglAcntAll.json", error_code=type(e).__name__,
                                   error_message=f"{key}: {e}")
                ctx.checkpoint()
        # 재수집으로 다시 받은 회사는 이번에 실패한 보고서가 없을 때만 해결
        for corp in {r.corp_code for r in todo} - failed_corps:
            ctx.resolve(corp)
        ctx.checkpoint()
    finally:
        client.close()
    log.info("재무제표: 보고서 %d개 중 받을 것 %d개 → 저장 %d (연결 %d, 별도 %d, 항목 %d, 겹친 계정 %d), "
             "자료 없음 %d, 접수번호 미확인 %d", len(reports), len(todo), saved, by_fs["CFS"], by_fs["OFS"],
             items_total, dups, no_data, unknown_rcept,
             extra={"event": "financial_summary", "total_count": len(todo), "success_count": saved,
                    "count": items_total, "ignored_count": no_data, "mismatch_count": unknown_rcept})
    return JobResult(total_count=len(todo), success_count=saved)
