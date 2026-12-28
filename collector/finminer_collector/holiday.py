"""공휴일 (#149). 공공데이터포털 한국천문연구원_특일 정보(getRestDeInfo) → public_holiday.

- 받은 그대로 저장한다 (원천). 거래일 달력(calc.trading_calendar)이 미래 예상값을 만들 때 읽는다.
- 연도마다 호출 1번 (한 해 약 20~30건). 기본은 올해·내년 (KST). 임시공휴일은 나중에 추가되므로 매일 다시 받는다.
- 한 해를 통째로 받아 맞춘다: 받은 행은 upsert, 그해에 있던 이 출처 행 중 이번에 없는 행은 지운다
  (공휴일이 취소·이름 변경된 경우). 받은 건수가 전체 건수와 다르면 클라이언트가 오류로 막는다.
- 연도마다 커밋한다 (#133). 끝나면 달력을 다시 계산하도록 params에 then: ["calc.trading_calendar"]을 준다 (cron).

작업: datagokr.holiday
  params: {"years": [2026, 2027]} (없으면 올해·내년)
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import psycopg

from .jobqueue import KST, JobContext, JobResult
from .jobs import register
from .sources.datagokr import DataGoKrClient

log = logging.getLogger(__name__)

JOB_TYPE = "datagokr.holiday"
SOURCE = "DATA_GO_KR"


@dataclass(frozen=True)
class Holiday:
    holiday_date: date
    name: str
    date_kind: str | None
    is_holiday: bool


def to_holidays(items: Iterable[dict[str, Any]]) -> list[Holiday]:
    out: dict[tuple[date, str], Holiday] = {}
    for item in items:
        d = datetime.strptime(str(item.get("locdate") or ""), "%Y%m%d").date()
        name = str(item.get("dateName") or "").strip()[:50]
        if not name:
            raise ValueError(f"공휴일 이름이 없습니다: {item}")
        kind = str(item.get("dateKind") or "").strip()[:2] or None
        out[(d, name)] = Holiday(d, name, kind, str(item.get("isHoliday") or "").strip().upper() == "Y")
    return list(out.values())


def save_year(conn: psycopg.Connection, year: int, rows: Sequence[Holiday]) -> tuple[int, int]:
    """(넣거나 바뀐 행, 지운 행). 그해의 이 출처 행을 이번에 받은 것과 똑같이 맞춘다."""
    dates, names = [r.holiday_date for r in rows], [r.name for r in rows]
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM public_holiday p
            WHERE p.source = %s AND p.holiday_date BETWEEN %s AND %s
              AND (p.holiday_date, p.name) NOT IN (SELECT * FROM unnest(%s::date[], %s::varchar[]))
            """,
            (SOURCE, date(year, 1, 1), date(year, 12, 31), dates, names),
        )
        removed = cur.rowcount
        changed = 0
        if rows:
            cur.execute(
                """
                INSERT INTO public_holiday (holiday_date, name, date_kind, is_holiday, source)
                SELECT *, %s FROM unnest(%s::date[], %s::varchar[], %s::varchar[], %s::boolean[])
                ON CONFLICT (holiday_date, name) DO UPDATE SET
                    date_kind = EXCLUDED.date_kind, is_holiday = EXCLUDED.is_holiday, source = EXCLUDED.source
                WHERE (public_holiday.date_kind, public_holiday.is_holiday, public_holiday.source)
                      IS DISTINCT FROM (EXCLUDED.date_kind, EXCLUDED.is_holiday, EXCLUDED.source)
                """,
                (SOURCE, dates, names, [r.date_kind for r in rows], [r.is_holiday for r in rows]),
            )
            changed = cur.rowcount
    return changed, removed


client_factory: Callable[[JobContext], DataGoKrClient] = lambda ctx: DataGoKrClient(ctx.redis, ctx.settings)  # noqa: E731


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    this_year = datetime.now(KST).year
    years = [int(y) for y in params.get("years") or (this_year, this_year + 1)]
    client = client_factory(ctx)
    total = changed = removed = holidays = 0
    try:
        for year in years:
            rows = to_holidays(client.holidays(year))
            if not rows:   # 아직 발표 전인 해이거나 출처가 비었다: 있던 행을 지우지 않는다
                log.warning("공휴일 %d년: 받은 행이 없어 그대로 둠", year, extra={"event": "holiday_empty", "count": 0})
                continue
            c, r = save_year(ctx.conn, year, rows)
            ctx.checkpoint()
            total += len(rows)
            changed += c
            removed += r
            holidays += sum(h.is_holiday for h in rows)
    finally:
        client.close()
    log.info("공휴일: %s년 %d건 (휴일 %d), 바뀐 행 %d, 지운 행 %d", "·".join(map(str, years)), total, holidays,
             changed, removed, extra={"event": "holiday_summary", "total_count": total, "success_count": holidays,
                                      "count": changed, "ignored_count": removed})
    return JobResult(total_count=total, success_count=total)
