"""DAG에서 쓰는 작업 묶음 (#207). 수집 작업 하나 = "큐에 넣기 → 끝날 때까지 기다리기" 두 단계.

실행은 수집기 워커가 하고, Airflow는 넣고 지켜보기만 한다 (A 방식, #203).
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pendulum
from airflow.sdk import get_current_context, task, task_group
from airflow.sdk.exceptions import AirflowFailException

from finminer_dags.conn import pg, redis_client
from finminer_dags.jobs import RunState, enqueue, run_state

KST = "Asia/Seoul"
POKE_SEC = 60


def kst_date(context: dict[str, Any]) -> date:
    """이 실행의 KST 날짜 (cron `--target-date today`와 같게). 예약 실행은 logical_date, 손으로 실행하면 run_after."""
    moment = context.get("logical_date") or context["dag_run"].run_after
    return pendulum.instance(moment).in_timezone(KST).date()


def collect(job_type: str, *, with_date: bool = False, params: dict[str, Any] | None = None,
            timeout_hours: float = 3, skip_on_timeout: bool = False):
    """수집 작업 하나의 작업 묶음 (TaskGroup). 그룹 이름은 작업 종류 (점 → 밑줄).

    - with_date: target_date에 이 실행의 KST 날짜를 넣는다 (일봉처럼 최근 N일을 받는 작업)
    - skip_on_timeout: 시간 안에 안 끝나면 실패 대신 건너뜀. DART 예산 초과로 다음 날로 미뤄지는 작업처럼
      안 끝나는 게 실패가 아닐 때 (작업은 큐에 남아 다음 날 이어서 돈다)
    """

    @task_group(group_id=job_type.replace(".", "_"))
    def group():

        @task(task_id="enqueue", retries=2)
        def put() -> str:
            ctx = get_current_context()
            target = kst_date(ctx).isoformat() if with_date else None
            job_id = enqueue(redis_client(), job_type, target_date=target, params=params)
            print(f"큐에 넣음: {job_type} target_date={target} params={params} job_id={job_id}")
            return job_id

        @task.sensor(task_id="wait", poke_interval=POKE_SEC, timeout=int(timeout_hours * 3600), mode="reschedule",
                     soft_fail=skip_on_timeout, retries=0)
        def wait(job_id: str) -> bool:
            with pg() as conn:
                state, error = run_state(conn, job_id)
            if state is RunState.FAILED:
                # 재시도 한도를 넘긴 최종 실패. Airflow에서 다시 돌리지 않는다 (워커가 이미 재시도함)
                raise AirflowFailException(f"{job_type} 최종 실패 (job_id={job_id}): {error}")
            return state is RunState.SUCCESS

        wait(put())

    return group()
