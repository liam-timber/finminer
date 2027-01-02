"""Airflow DAG 도우미(airflow/dags/finminer_dags/jobs.py, #207)가 수집기와 맞는지.

DAG가 넣은 메시지를 수집기 워커가 그대로 꺼내 실행하고, 실행 기록(job_id 마지막 행)으로 결과를 판단하는지 본다.
jobs.py는 Airflow를 import하지 않아 수집기 테스트 환경에서 불러 쓸 수 있다.
"""

import importlib.util
import json
import time
from pathlib import Path

from finminer_collector.config import Settings
from finminer_collector.jobqueue import FIELD, Job, JobQueue, Worker

SPEC = importlib.util.spec_from_file_location(
    "finminer_dags_jobs", Path(__file__).resolve().parents[2] / "airflow" / "dags" / "finminer_dags" / "jobs.py")
af = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(af)


def test_message_matches_collector_job_format(settings):
    job_id, raw = af.job_message("ls.daily_price", target_date="2027-01-04", params={"lookback_days": 14})
    job = Job.from_json(raw)
    assert (job.type, job.target_date, job.params, job.attempt, job.id) == (
        "ls.daily_price", "2027-01-04", {"lookback_days": 14}, 1, job_id)
    assert raw == job.to_json()                                  # 수집기가 넣는 것과 글자까지 같다
    defaults = Settings.model_fields
    assert (af.JOB_STREAM, af.FIELD, af.STREAM_MAXLEN) == (
        defaults["job_stream"].default, FIELD, defaults["job_stream_maxlen"].default)   # 수집기 기본 설정과 같다


def test_state_of_each_status():
    assert af.state_of(None) is af.RunState.WAITING
    for s in ("RUNNING", "RETRYING", "DEFERRED"):
        assert af.state_of(s) is af.RunState.WAITING
    assert af.state_of("SUCCESS") is af.RunState.SUCCESS
    assert af.state_of("FAILED") is af.RunState.FAILED


def ok(ctx, params):
    return None


def always_fails(ctx, params):
    raise RuntimeError("boom")


def test_worker_runs_airflow_message_and_state_follows_job_id(redis_client, settings, pool, monkeypatch):
    monkeypatch.setattr(af, "JOB_STREAM", settings.job_stream)          # 테스트는 job:test 스트림
    queue = JobQueue(redis_client, settings)
    queue.ensure_group()
    worker = Worker(queue, pool, {"demo.ok": ok, "demo.fail": always_fails}, consumer="w1", retry_base_sec=0.05)

    ok_id = af.enqueue(redis_client, "demo.ok", target_date="2027-01-04")
    fail_id = af.enqueue(redis_client, "demo.fail")
    with pool.connection() as conn:
        assert af.run_state(conn, ok_id) == (af.RunState.WAITING, None)      # 아직 안 꺼냄

    worker.run_once(block_ms=100)        # demo.ok 성공
    worker.run_once(block_ms=100)        # demo.fail 1회차 실패 → 재시도 예정
    with pool.connection() as conn:
        assert af.run_state(conn, ok_id)[0] is af.RunState.SUCCESS
        assert af.run_state(conn, fail_id)[0] is af.RunState.WAITING         # RETRYING은 기다림
    for _ in range(settings.job_max_attempts):
        time.sleep(0.1)
        worker.run_once(block_ms=100)
    with pool.connection() as conn:
        state, error = af.run_state(conn, fail_id)
        conn.execute("TRUNCATE collection_failure, collection_run RESTART IDENTITY CASCADE")
        conn.commit()
    assert state is af.RunState.FAILED and "boom" in error
    assert json.loads(redis_client.xrange(settings.job_stream)[0][1][FIELD])["id"] == ok_id
