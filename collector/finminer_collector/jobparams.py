"""작업 params 공통 해석.

기간: {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"} 또는 target_date + {"lookback_days": N}.
- from/to가 있으면 그대로 (백필)
- 없으면 to = target_date, from = target_date - lookback_days (기본 0 = 그날 하루)
매일 수집은 lookback_days=14(약 10거래일)로 넣는다 (#95). t8410·t1717은 한 번 호출에 500·250일을 주므로
종목당 호출 수는 하루치와 같고, 서버가 꺼졌던 날·실패한 날·늦은 정정을 다음 날 수집이 메운다.
"""

from datetime import date, timedelta
from typing import Any

MAX_LOOKBACK_DAYS = 3650


def resolve_range(params: dict[str, Any], target_date: date | None, job_type: str) -> tuple[date, date]:
    end = date.fromisoformat(params["to"]) if params.get("to") else target_date
    if end is None:
        raise ValueError(f"{job_type}: params.to 또는 target_date가 필요합니다")
    if params.get("from"):
        start = date.fromisoformat(params["from"])
    else:
        lookback = int(params.get("lookback_days") or 0)
        if not 0 <= lookback <= MAX_LOOKBACK_DAYS:
            raise ValueError(f"{job_type}: lookback_days는 0~{MAX_LOOKBACK_DAYS}: {lookback}")
        start = end - timedelta(days=lookback)
    if start > end:
        raise ValueError(f"{job_type}: from({start})이 to({end})보다 늦습니다")
    return start, end
