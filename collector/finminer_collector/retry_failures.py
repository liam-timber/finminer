"""실패 수집 재시도 (#84).

collection_failure의 미해결(resolved_at IS NULL) 건을 원래 작업 조건(collection_run)으로 다시 큐에 넣는다.

- 종목 단위 실패 (핸들러가 ctx.record_failure로 남긴 것, tr_id 있음): 같은 조건으로 묶어
  실패한 대상만 다시 넣는다. 예: ls.investor_flow는 stock_codes에 실패한 종목코드만.
- 작업 전체 실패 (워커 재시도 한도 초과, tr_id 없음): 같은 조건으로 작업 전체를 다시 넣는다.
- 넣은 작업은 params["_retry_failures"]로 원래 실패 id를 들고 간다. 성공하면 해결(resolved_at),
  또 실패하면 원래 행의 retry_count가 오른다 (jobqueue 참고).
- retry_count가 max_retry_count 이상이면 자동 재시도에서 빼고 남겨 둔다. 사람이 원인을 본다.
- 이미 넣었는데 아직 처리되지 않은 실패는 다시 넣지 않는다 (Redis 키 job:retry:failure:<id>, TTL).
- 다시 해도 소용없는 실패(UNKNOWN_JOB)와 이 작업 자신의 실패는 대상이 아니다.

작업: collector.retry_failures
  params: {"job_names": ["ls.investor_flow"] (없으면 전부), "max_retry_count": 5, "limit": 10000}
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date
from typing import Any

from . import runs
from .jobqueue import RETRY_FAILURES_PARAM, WHOLE_JOB, Job, JobContext, JobQueue, JobResult
from .jobs import register

log = logging.getLogger(__name__)

JOB_TYPE = "collector.retry_failures"
DEFAULT_MAX_RETRY_COUNT = 5
NOT_RETRYABLE_ERROR_CODES = ["UNKNOWN_JOB"]
QUEUED_KEY = "job:retry:failure:{id}"
QUEUED_TTL_SEC = 6 * 3600  # 그 안에 처리되지 않으면 다시 넣을 수 있다

# 종목 단위 재수집을 지원하는 작업 → 대상 목록을 받는 params 이름
TARGET_PARAMS: dict[str, str] = {
    "ls.investor_flow": "stock_codes",
    "ls.daily_price": "stock_codes",
    "ls.price_adjustment": "stock_codes",
    "dart.disclosure": "corp_codes",
    "calc.price_adjusted": "stock_codes",   # #183: 실패 종목만 (전체 계산을 다시 넣어 20:40 계산과 겹쳤다)
    "ls.index_daily": "index_codes",        # #26: 실패한 지수만
    "dart.financial": "corp_codes",         # #183: 실패한 회사만 (이미 받은 보고서는 건너뜀)
}


def _base_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """원래 실행 조건에서 실행 기록용 키를 뺀다."""
    return {k: v for k, v in (params or {}).items() if k != "_attempt"}


def _group_key(job_name: str, target_date: date | None, params: dict[str, Any]) -> str:
    return json.dumps([job_name, target_date.isoformat() if target_date else None, params],
                      ensure_ascii=False, sort_keys=True, default=str)


@register(JOB_TYPE)
def handle(ctx: JobContext, params: dict[str, Any]) -> JobResult:
    failures = runs.unresolved_failures(
        ctx.conn,
        max_retry_count=int(params.get("max_retry_count", DEFAULT_MAX_RETRY_COUNT)),
        exclude_error_codes=NOT_RETRYABLE_ERROR_CODES,
        exclude_job_names=[JOB_TYPE],
        job_names=params.get("job_names"),
        limit=int(params.get("limit", 10_000)),
    )

    # 대상별 실패: (작업, 기준일, 조건) → {대상: [failure id]}
    per_target: dict[str, dict[str, Any]] = {}
    whole_jobs: list[Job] = []
    skipped = 0
    for f in failures:
        if not ctx.redis.set(QUEUED_KEY.format(id=f["id"]), "1", nx=True, ex=QUEUED_TTL_SEC):
            skipped += 1  # 이미 넣었고 아직 처리 전
            continue
        base = _base_params(f["params"])
        target_param = TARGET_PARAMS.get(f["job_name"])
        if target_param and f["tr_id"] is not None:
            # 원래 조건에서 대상 목록과 이전 재시도 표시는 빼고 묶는다
            group_params = {k: v for k, v in base.items() if k not in (target_param, RETRY_FAILURES_PARAM)}
            key = _group_key(f["job_name"], f["target_date"], group_params)
            group = per_target.setdefault(key, {"job_name": f["job_name"], "target_date": f["target_date"],
                                                "params": group_params, "target_param": target_param,
                                                "ids": defaultdict(list)})
            group["ids"][f["target_key"]].append(f["id"])
        else:
            retry_map = dict(base.get(RETRY_FAILURES_PARAM) or {})
            retry_map[WHOLE_JOB] = [f["id"]]
            whole_jobs.append(Job(
                type=f["job_name"],
                params={**base, RETRY_FAILURES_PARAM: retry_map},
                target_date=f["target_date"].isoformat() if f["target_date"] else None,
            ))

    jobs = list(whole_jobs)
    for group in per_target.values():
        ids: dict[str, list[int]] = dict(group["ids"])
        jobs.append(Job(
            type=group["job_name"],
            params={**group["params"], group["target_param"]: sorted(ids), RETRY_FAILURES_PARAM: ids},
            target_date=group["target_date"].isoformat() if group["target_date"] else None,
        ))

    queue = JobQueue(ctx.redis, ctx.settings)
    for job in jobs:
        queue.enqueue(job)
        log.info("재수집 작업 넣음: %s %s 대상 %d", job.type, job.target_date,
                 len(job.params.get(RETRY_FAILURES_PARAM, {})))
    log.info("실패 재수집: 미해결 %d건 중 %d건을 작업 %d개로 넣음 (이미 대기 중 %d건)",
             len(failures), len(failures) - skipped, len(jobs), skipped)
    return JobResult(total_count=len(failures), success_count=len(failures) - skipped)
