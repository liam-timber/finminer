"""투자자별 일별 순매수 수집 (LS t1717 → daily_investor_flow, #27).

- 요청: gubun=0(일간 순매수), exchgubun=K(KRX 기준). 응답은 최근 날짜부터 내림차순.
- 한 번에 최대 약 250거래일만 오고 연속 조회(tr_cont)가 없다. 그래서 기간을 뒤에서부터 잘라 여러 번 부른다:
  받은 가장 오래된 날짜 하루 전을 다음 todt로.
- 한 날짜의 tjj 값이 전부 0이면 저장하지 않는다. 2003년 이전처럼 제공되지 않는 날인데
  0으로 넣으면 "순매수 0"으로 잘못 읽힌다.
- 저장은 가로형(종목·날짜 하나에 1행, 투자자 15종이 컬럼).
- 합계 항목(기관계·외국인계·기타계)도 원본 그대로 저장한다 (원천은 고치지 않음). 개별 합과 다르면 종목마다 한 줄로
  요약해 남긴다: 기관계에 국가·지자체가 포함된 알려진 경우(2018-11 이전)는 INFO, 그 밖은 WARNING (#89).

작업: ls.investor_flow
  params: {"stock_codes": ["005930", ...] (없으면 그날 상장 중인 전 종목), "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}
  from/to가 없으면 작업의 target_date 하루.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import psycopg

from .db import stock_periods, upsert
from .jobqueue import JobContext, JobResult
from .jobs import register
from .sources.ls import LsClient

log = logging.getLogger(__name__)

TR_CD = "t1717"
SOURCE = "LS"
JOB_TYPE = "ls.investor_flow"
MAX_WINDOWS = 200  # 기간 자르기 무한 반복 방지 (250거래일 × 200 ≈ 200년)

# LS tjj 코드 → daily_investor_flow 컬럼 접두어 (<접두어>_net, <접두어>_price). 명세: tr_cd/ LS t1717 OutBlock
INVESTOR_CODES: dict[str, str] = {
    "0000": "private_equity",        # 사모펀드
    "0001": "financial_investment",  # 증권
    "0002": "insurance",             # 보험
    "0003": "investment_trust",      # 투신
    "0004": "bank",                  # 은행
    "0005": "other_financial",       # 종금
    "0006": "pension_fund",          # 기금
    "0007": "other_corporation",     # 기타법인
    "0008": "individual",            # 개인
    "0009": "registered_foreign",    # 등록외국인
    "0010": "unregistered_foreign",  # 미등록외국인
    "0011": "state",                 # 국가외
    "0018": "institution_total",     # 기관계 = 0000~0006
    "0016": "foreign_total",         # 외인계 = 0009 + 0010
    "0017": "other_total",           # 기타계 = 0007 + 0011
}
VALUE_COLUMNS: list[str] = [f"{p}_{kind}" for p in INVESTOR_CODES.values() for kind in ("net", "price")]

# 합계 항목 = 개별 항목 합 (실측 확인: 2026-12-21 005930)
SUM_RULES: dict[str, tuple[str, ...]] = {
    "0018": ("0000", "0001", "0002", "0003", "0004", "0005", "0006"),
    "0016": ("0009", "0010"),
    "0017": ("0007", "0011"),
}
# 모든 매수 = 모든 매도이므로 네 그룹 순매수 합은 0
ZERO_SUM_GROUPS = ("0018", "0016", "0017", "0008")
# 개별 투자자 12개 (합계 항목 제외). 이 합도 0이어야 한다
INDIVIDUAL_CODES = ("0000", "0001", "0002", "0003", "0004", "0005", "0006",
                    "0007", "0008", "0009", "0010", "0011")

# 불일치 종류 (#89)
# - institution_includes_state: LS 기관계(tjj0018) = 기관 개별 합(0000~0006) + 국가·지자체(0011).
#   2018-11 이전 데이터에서 국가가 기관계에도 들어가 있다 (기타계에도 있어 네 그룹 합 ≠ 0).
#   실측: 000050 2004~2026 불일치 635일 중 632일, 005930·000660·035720 2012~2018 전부 이 경우.
#   원본은 그대로 저장하고, 분석에서 기관 순매수는 개별 합(0000~0006)으로 계산한다
# - other: 그 밖의 불일치. 예상하지 못한 것이라 경고
MISMATCH_INSTITUTION_INCLUDES_STATE = "institution_includes_state"
MISMATCH_OTHER = "other"
MISMATCH_EXAMPLES = 3


@dataclass(frozen=True)
class FlowDay:
    trade_date: date
    net_volume: dict[str, int]          # tjj 코드 → 순매수량
    avg_price: dict[str, int | None]    # tjj 코드 → 단가 (0이면 None)

    def check_sums(self) -> list[str]:
        """합계 항목이 개별 합과 다르면 설명 문자열 목록."""
        problems = []
        for total, parts in SUM_RULES.items():
            expected = sum(self.net_volume[p] for p in parts)
            if self.net_volume[total] != expected:
                problems.append(f"tjj{total}={self.net_volume[total]} != 합 {expected}")
        group_sum = sum(self.net_volume[g] for g in ZERO_SUM_GROUPS)
        if group_sum != 0:
            problems.append(f"기관계+외국인계+기타계+개인 = {group_sum} (0이어야 함)")
        return problems

    def mismatch(self) -> tuple[str, int] | None:
        """합계가 어긋나면 (종류, 차이), 맞으면 None."""
        net = self.net_volume
        institution_diff = net["0018"] - sum(net[p] for p in SUM_RULES["0018"])
        foreign_ok = net["0016"] == sum(net[p] for p in SUM_RULES["0016"])
        other_ok = net["0017"] == sum(net[p] for p in SUM_RULES["0017"])
        individual_sum = sum(net[c] for c in INDIVIDUAL_CODES)
        if institution_diff == 0 and foreign_ok and other_ok and individual_sum == 0:
            return None
        if (institution_diff != 0 and institution_diff == net["0011"]
                and foreign_ok and other_ok and individual_sum == 0):
            return MISMATCH_INSTITUTION_INCLUDES_STATE, institution_diff
        return MISMATCH_OTHER, individual_sum if individual_sum != 0 else institution_diff


def log_sum_mismatches(stock_code: str, days: Sequence[FlowDay]) -> dict[str, int]:
    """합계 불일치를 종류마다 한 줄로 요약해 남긴다 (날마다 남기면 백필에서 로그가 넘침, #89).
    돌려주는 값: 종류 → 불일치 일수."""
    found: dict[str, list[tuple[FlowDay, int]]] = {}
    for day in days:
        result = day.mismatch()
        if result is not None:
            found.setdefault(result[0], []).append((day, result[1]))
    for kind, items in found.items():
        dates = [d.trade_date for d, _ in items]
        max_diff = max((diff for _, diff in items), key=abs)
        extra = {"event": "sum_mismatch", "kind": kind, "tr_cd": TR_CD, "stock_code": stock_code,
                 "count": len(items), "first_date": min(dates).isoformat(), "last_date": max(dates).isoformat(),
                 "max_diff": max_diff}
        if kind == MISMATCH_INSTITUTION_INCLUDES_STATE:
            log.info("t1717 %s: 기관계에 국가·지자체가 포함된 날 %d일 (%s~%s). 알려진 집계 차이라 원본 그대로 저장",
                     stock_code, len(items), min(dates), max(dates), extra=extra)
        else:
            examples = "; ".join(f"{d.trade_date}: " + ", ".join(d.check_sums()) for d, _ in items[:MISMATCH_EXAMPLES])
            log.warning("t1717 %s: 예상 밖의 합계 불일치 %d일 (%s~%s). 예: %s", stock_code, len(items),
                        min(dates), max(dates), examples, extra=extra)
    return {kind: len(items) for kind, items in found.items()}


def parse_out_block(out_block: Sequence[dict[str, Any]]) -> list[FlowDay]:
    """t1717OutBlock 행들을 FlowDay로. 값이 전부 0인 날은 뺀다."""
    days = []
    for row in out_block:
        net = {code: int(row[f"tjj{code}_vol"]) for code in INVESTOR_CODES}
        dan = {code: int(row[f"tjj{code}_dan"]) for code in INVESTOR_CODES}
        if not any(net.values()) and not any(dan.values()):
            continue
        days.append(FlowDay(
            trade_date=datetime.strptime(row["date"], "%Y%m%d").date(),
            net_volume=net,
            avg_price={code: (v if v > 0 else None) for code, v in dan.items()},
        ))
    return days


def fetch_range(client: LsClient, stock_code: str, start: date, end: date) -> list[FlowDay]:
    """start~end(포함) 일별 순매수. 응답 한도(약 250거래일) 때문에 기간을 뒤에서부터 잘라 부른다."""
    result: dict[date, FlowDay] = {}
    todt = end
    for _ in range(MAX_WINDOWS):
        if todt < start:
            break
        response = client.call(TR_CD, {"t1717InBlock": {
            "shcode": stock_code, "gubun": "0",
            "fromdt": start.strftime("%Y%m%d"), "todt": todt.strftime("%Y%m%d"),
            "exchgubun": "K",
        }})
        rows = response.body.get("t1717OutBlock") or []
        if not rows:
            break
        for day in parse_out_block(rows):
            if start <= day.trade_date <= end:
                result[day.trade_date] = day
        oldest = min(datetime.strptime(r["date"], "%Y%m%d").date() for r in rows)
        if oldest <= start:
            break
        todt = oldest - timedelta(days=1)
    else:
        raise RuntimeError(f"t1717 기간 자르기가 {MAX_WINDOWS}번을 넘음: {stock_code} {start}~{end}")
    return [result[d] for d in sorted(result)]


def to_rows(stock_id: int, days: Sequence[FlowDay]) -> list[dict[str, Any]]:
    """가로형: 날짜 하나에 1행, 투자자마다 _net·_price 컬럼."""
    rows = []
    for day in days:
        row: dict[str, Any] = {"stock_id": stock_id, "trade_date": day.trade_date}
        for code, prefix in INVESTOR_CODES.items():
            row[f"{prefix}_net"] = day.net_volume[code]
            row[f"{prefix}_price"] = day.avg_price[code]
        row["source"] = SOURCE
        rows.append(row)
    return rows


def save(conn: psycopg.Connection, stock_code: str, days: Sequence[FlowDay]) -> int:
    """날짜마다 그날 그 코드였던 종목(stock_id)에 저장한다. 종목코드 재사용 대비 (생존자 편향 방지)."""
    periods = stock_periods(conn, stock_code)
    by_stock: dict[int, list[FlowDay]] = {}
    skipped = 0
    log_sum_mismatches(stock_code, days)
    for day in days:
        stock_id = next((p.id for p in periods if p.active_on(day.trade_date)), None)
        if stock_id is None:
            skipped += 1
            continue
        by_stock.setdefault(stock_id, []).append(day)
    if skipped:
        log.warning("t1717 %s: 상장 기간에 맞는 종목이 없어 %d일 건너뜀", stock_code, skipped)
    count = 0
    for stock_id, stock_days in by_stock.items():
        count += upsert(conn, "daily_investor_flow", to_rows(stock_id, stock_days),
                        ["stock_id", "trade_date"],
                        update_columns=[*VALUE_COLUMNS, "source", "collected_at"])
    return count


# ── 작업 핸들러 ─────────────────────────────────────────

# 테스트에서 가짜 LS 클라이언트로 바꿔 끼운다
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

    codes: list[str] = params.get("stock_codes") or _active_codes(ctx.conn, end)
    client = client_factory(ctx)
    success = 0
    try:
        for code in codes:
            try:
                days = fetch_range(client, code, start, end)
                save(ctx.conn, code, days)
                ctx.resolve(code)
                success += 1
            except Exception as e:  # noqa: BLE001 - 종목 하나 실패는 기록하고 다음 종목으로
                log.warning("t1717 실패 %s: %s", code, e, extra={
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
