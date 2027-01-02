"""연결 확인 DAG (#203, 1단계). Airflow에서 finminer Redis 작업 큐와 DB가 보이는지만 본다. 아무것도 쓰지 않는다.

손으로만 실행 (schedule=None). 수집 DAG(아침·저녁)는 2단계.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from airflow.sdk import dag, task

from finminer_dags.conn import pg, redis_client


@dag(schedule=None, start_date=datetime(2027, 1, 1, tzinfo=ZoneInfo("Asia/Seoul")), catchup=False,
     tags=["finminer", "check"])
def finminer_healthcheck():

    @task
    def check_redis() -> dict:
        r = redis_client()
        groups = {s: r.xinfo_groups(s) for s in ("job:collect", "job:backfill") if r.exists(s)}
        return {s: [{"pending": g["pending"], "lag": g.get("lag")} for g in gs] for s, gs in groups.items()}

    @task
    def check_db() -> dict:
        with pg() as conn:
            rows = conn.execute(
                """SELECT status, count(*) FROM collection_run WHERE started_at > now() - interval '24 hours'
                   GROUP BY 1 ORDER BY 1""").fetchall()
        return {status: n for status, n in rows}

    check_redis()
    check_db()


finminer_healthcheck()
