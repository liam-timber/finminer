"""실패 재수집 (#207). 평일 21:00 KST. cron 21:00 줄을 대신한다.

저녁 DAG 끝에 붙이지 않는다: 붙이면 앞 작업이 실패해도 마지막 작업(재수집)이 성공해 DAG 전체가 성공으로 보인다.
재수집 작업은 미해결 실패를 원래 조건으로 다시 큐에 넣기만 한다 (실제 재수집은 워커가).
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import dag

from finminer_dags.tasks import KST, collect


@dag(
    dag_id="finminer_retry",
    schedule="0 21 * * 1-5",
    start_date=pendulum.datetime(2027, 1, 1, tz=KST),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=1),
    tags=["finminer", "daily"],
)
def finminer_retry():
    collect("collector.retry_failures", timeout_hours=0.5)


finminer_retry()
