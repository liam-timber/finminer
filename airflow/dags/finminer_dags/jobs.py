"""finminer 작업 큐에 넣고 결과 보기 (#207). Airflow를 import하지 않는다 (수집기 테스트에서도 불러 쓴다).

- 넣기: 수집기 `scripts/enqueue.sh`(= `python -m finminer_collector enqueue`)와 같은 메시지를 같은 스트림에 넣는다.
  형식은 수집기 jobqueue.Job.to_json과 같아야 한다: job:collect 스트림, 필드 "job", JSON {type, params, target_date,
  attempt, id}. 수집기 쪽을 바꾸면 여기도 바꾼다 (collector/tests/test_airflow_jobs.py가 둘을 맞춰 본다)
- 결과: 워커가 남긴 collection_run에서 그 작업 ID(job_id, #203)의 마지막 행. 재시도·미룸은 같은 ID로 행이 쌓인다
"""

from __future__ import annotations

import json
import uuid
from enum import Enum
from typing import Any

import psycopg
import redis

JOB_STREAM = "job:collect"   # 수집기 Settings.job_stream (매일·예약 작업은 우선 큐)
FIELD = "job"                # 수집기 jobqueue.FIELD
STREAM_MAXLEN = 50_000       # 수집기 Settings.job_stream_maxlen


class RunState(Enum):
    WAITING = "waiting"     # 아직 꺼내지 않았거나 처리 중·재시도 예정·미룸
    SUCCESS = "success"
    FAILED = "failed"       # 최종 실패 (재시도 한도를 넘김)


def job_message(job_type: str, *, target_date: str | None = None, params: dict[str, Any] | None = None,
                job_id: str | None = None) -> tuple[str, str]:
    """(작업 ID, 큐에 넣을 JSON). 수집기 Job.to_json과 같은 모양 (키 정렬, 한글 그대로)."""
    job_id = job_id or uuid.uuid4().hex
    body = {"type": job_type, "params": params or {}, "target_date": target_date, "attempt": 1, "id": job_id}
    return job_id, json.dumps(body, ensure_ascii=False, sort_keys=True)


def enqueue(client: redis.Redis, job_type: str, *, target_date: str | None = None,
            params: dict[str, Any] | None = None) -> str:
    """작업 하나를 넣고 작업 ID를 돌려준다."""
    job_id, raw = job_message(job_type, target_date=target_date, params=params)
    client.xadd(JOB_STREAM, {FIELD: raw}, maxlen=STREAM_MAXLEN, approximate=True)
    return job_id


def state_of(status: str | None) -> RunState:
    """collection_run.status (마지막 행) → 기다릴지·끝났는지. 행이 없으면 아직 안 꺼낸 것."""
    if status == "SUCCESS":
        return RunState.SUCCESS
    if status == "FAILED":
        return RunState.FAILED
    return RunState.WAITING   # None, RUNNING, RETRYING, DEFERRED


def run_state(conn: psycopg.Connection, job_id: str) -> tuple[RunState, str | None]:
    """(상태, 마지막 오류 메시지). 같은 작업 ID의 마지막 실행 기록으로 판단한다."""
    row = conn.execute(
        "SELECT status, error_message FROM collection_run WHERE job_id = %s ORDER BY id DESC LIMIT 1",
        (job_id,)).fetchone()
    if row is None:
        return RunState.WAITING, None
    return state_of(row[0]), row[1]
