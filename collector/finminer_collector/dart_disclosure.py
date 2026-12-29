"""DART 공시 목록 (#16). 공시 본문은 받지 않고 목록(메타데이터)만.

- 저장: disclosure (접수번호 유일). 우리 company에 있는 회사의 공시만 (#125 회사 매핑)
- available_date = 접수일 다음 거래일 (trading_calendar, #12). 접수 시각이 없어 장중·장후 공시를 보수적으로
  다음 거래일로 본다. 달력 밖 날짜(미래 등)는 다음 평일로
- 원본과 정정본을 모두 받는다 (last_reprt_at=N). PIT는 원본이 언제 나왔는지가 기준이라서
- 정정 여부는 제목 머리말([기재정정] 등)로만 판단한다. DART 비고(rm)의 '정'은 "나중에 정정된 원본" 표시라
  정정본 여부와 다르다 (rm은 원본 그대로 remark에)
- category: 제목으로 분류 → 후속 수집(재무 #17, 배당 #18) 라우팅
- 멱등: 접수번호 기준 upsert

작업: dart.disclosure
  - 회사별 (백필): {"corp_codes": [...], "from": "2001-01-01", "to": ...}  회사 하나씩 기간 전체
  - 시장 전체 (매일): target_date + {"lookback_days": 7} 또는 {"from", "to"}  유가(Y)·코스닥(K) 각각,
    회사를 지정하지 않는 조회는 기간 3개월 제한(확인 필요)이라 3개월 이하로 나눠 받는다
"""

from __future__ import annotations

import bisect
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import psycopg

from .jobqueue import DeferJob, JobContext, JobResult
from .jobparams import resolve_range
from .jobs import register
from .sources.dart import DartClient

log = logging.getLogger(__name__)

JOB_TYPE = "dart.disclosure"
MARKET_WINDOW_DAYS = 90         # 회사 미지정 조회 기간 제한 (3개월, 확인 필요)보다 짧게
MARKET_CORP_CLS = ("Y", "K")   # 유가증권·코스닥 (우리 company는 상장 회사만)
CORRECTION_PREFIX = re.compile(r"^\[(기재정정|첨부정정|첨부추가|정정)\]")

# 분류 규칙: 위에서부터 처음 맞는 것. DB CHECK(chk_disclosure_category)와 같은 값
CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("DESIGNATION", re.compile(r"관리종목|투자주의|투자경고|투자위험|매매거래정지|거래정지|상장폐지|상장적격성|불성실공시|단기과열")),
    ("DIVIDEND", re.compile(r"배당")),
    ("CORPORATE_ACTION", re.compile(r"증자|감자|주식분할|주식병합|액면분할|액면병합|합병|분할|주식교환|주식이전")),
    ("PERIODIC", re.compile(r"사업보고서|반기보고서|분기보고서")),
]


def classify(report_name: str) -> tuple[str, bool]:
    """(category, 정정본 여부). 정정 머리말을 떼고 분류한다."""
    name = report_name.strip()
    is_correction = bool(CORRECTION_PREFIX.match(name))
    body = CORRECTION_PREFIX.sub("", name).strip()
    for category, pattern in CATEGORY_RULES:
        if pattern.search(body):
            return category, is_correction
    return "OTHER", is_correction


class TradingDays:
    """접수일 → 다음 거래일. 달력을 한 번 읽어 메모리에서 찾는다."""

    def __init__(self, open_days: Iterable[date]) -> None:
        self._days = sorted(open_days)

    @classmethod
    def load(cls, conn: psycopg.Connection) -> TradingDays:
        return cls(r[0] for r in conn.execute("SELECT trade_date FROM trading_calendar WHERE is_open").fetchall())

    def next_after(self, d: date) -> date:
        i = bisect.bisect_right(self._days, d)
        if i < len(self._days):
            return self._days[i]
        n = d + timedelta(days=1)                # 달력 밖: 다음 평일
        while n.weekday() >= 5:
            n += timedelta(days=1)
        return n


@dataclass(frozen=True)
class Row:
    rcept_no: str
    company_id: int
    report_name: str
    category: str
    filer_name: str | None
    rcept_date: date
    available_date: date
    is_correction: bool
    remark: str | None


def to_rows(items: Iterable[dict[str, Any]], companies: dict[str, int], days: TradingDays) -> tuple[list[Row], int]:
    """우리 회사의 공시만 Row로. 건너뛴 수(다른 회사)도 돌려준다."""
    rows, skipped = [], 0
    for item in items:
        company_id = companies.get(item.get("corp_code", ""))
        if company_id is None:
            skipped += 1
            continue
        rcept_date = datetime.strptime(item["rcept_dt"], "%Y%m%d").date()
        category, is_correction = classify(item.get("report_nm") or "")
        rows.append(Row(
            rcept_no=item["rcept_no"], company_id=company_id, report_name=(item.get("report_nm") or "").strip()[:300],
            category=category, filer_name=(item.get("flr_nm") or "").strip()[:100] or None, rcept_date=rcept_date,
            available_date=days.next_after(rcept_date), is_correction=is_correction,
            remark=(item.get("rm") or "").strip()[:20] or None))
    return rows, skipped


def save(conn: psycopg.Connection, rows: Sequence[Row]) -> int:
    if not rows:
        return 0
    unique = {r.rcept_no: r for r in rows}.values()   # 같은 접수번호가 페이지 경계에서 겹쳐도 한 번만
    cols = ["rcept_no", "company_id", "report_name", "category", "filer_name", "rcept_date", "available_date",
            "is_correction", "remark"]
    with conn.cursor() as cur:
        cur.execute(
            f"""
            INSERT INTO disclosure ({", ".join(cols)})
            SELECT * FROM unnest(%s::varchar[], %s::int[], %s::varchar[], %s::varchar[], %s::varchar[], %s::date[],
                                 %s::date[], %s::boolean[], %s::varchar[])
            ON CONFLICT (rcept_no) DO UPDATE SET
                report_name = EXCLUDED.report_name, category = EXCLUDED.category, filer_name = EXCLUDED.filer_name,
                available_date = EXCLUDED.available_date, is_correction = EXCLUDED.is_correction,
                remark = EXCLUDED.remark
            """,
            tuple([getattr(r, c) for r in unique] for c in cols),
        )
        return cur.rowcount


def market_windows(start: date, end: date) -> list[tuple[date, date]]:
    windows, s = [], start
    while s <= end:
        e = min(end, s + timedelta(days=MARKET_WINDOW_DAYS - 1))
        windows.append((s, e))
        s = e + timedelta(days=1)
    return windows


# ── 작업 핸들러 ─────────────────────────────────────────

client_factory: Callable[[JobContext], DartClient] = lambda ctx: DartClient(  # noqa: E731
    ctx.redis, ctx.settings, backfill=ctx.backfill)


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    start, end = resolve_range(params, ctx.job.target_date_value or date.today(), JOB_TYPE)
    companies = dict(ctx.conn.execute("SELECT corp_code, id FROM company").fetchall())
    if not companies:
        raise RuntimeError(f"{JOB_TYPE}: company가 비어 있습니다 (dart.company 먼저)")
    days = TradingDays.load(ctx.conn)
    client = client_factory(ctx)
    saved = skipped = 0
    corp_codes: list[str] = params.get("corp_codes") or []
    success = 0
    try:
        if corp_codes:
            for code in corp_codes:
                try:
                    items = client.disclosures(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), corp_code=code)
                    rows, skip = to_rows(items, companies, days)
                    saved += save(ctx.conn, rows)
                    skipped += skip
                    ctx.resolve(code)
                    ctx.checkpoint()
                    success += 1
                except DeferJob:
                    raise   # 하루 예산 초과: 실패가 아니라 작업 전체를 다음 날로 (#135)
                except Exception as e:  # noqa: BLE001 - 회사 하나 실패는 기록하고 다음 회사로
                    ctx.discard()
                    log.warning("DART 공시 목록 실패 %s: %s", code, e, extra={
                        "event": "target_failed", "error_code": type(e).__name__})
                    ctx.record_failure(code, tr_id="list.json", error_code=type(e).__name__, error_message=str(e))
                    ctx.checkpoint()
            total = len(corp_codes)
        else:
            windows = market_windows(start, end)
            for s, e in windows:
                for cls in MARKET_CORP_CLS:
                    rows, skip = to_rows(client.disclosures(s.strftime("%Y%m%d"), e.strftime("%Y%m%d"), corp_cls=cls),
                                         companies, days)
                    saved += save(ctx.conn, rows)
                    skipped += skip
            total = success = len(windows) * len(MARKET_CORP_CLS)
    finally:
        client.close()
    log.info("공시 목록: %s~%s 저장 %d건 (우리 회사 아님 %d건), %s", start, end, saved, skipped,
             f"회사 {len(corp_codes)}개" if corp_codes else "시장 전체", extra={
                 "event": "disclosure_summary", "count": saved, "first_date": start.isoformat(),
                 "last_date": end.isoformat(), "total_count": total, "success_count": success})
    return JobResult(total_count=total, success_count=success)
