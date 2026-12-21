"""완료 조건: 샘플 작업이 큐 → 워커 → DB upsert → 실행 기록까지 동작.

샘플 핸들러는 테스트 안에만 있다. 운영 코드에는 가짜 데이터를 만드는 작업을 두지 않는다.
"""

import time
from datetime import date

from finminer_collector.db import upsert
from finminer_collector.jobqueue import Job, JobContext, JobQueue, JobResult, Worker


def demo_calendar(ctx: JobContext, params: dict) -> JobResult:
    rows = [{"trade_date": date.fromisoformat(d), "is_open": True, "note": "demo"} for d in params["dates"]]
    upsert(ctx.conn, "trading_calendar", rows, ["trade_date"])
    return JobResult(total_count=len(rows), success_count=len(rows))


def always_fails(ctx: JobContext, params: dict) -> JobResult:
    # 실패하면 같은 트랜잭션의 데이터도 롤백되어야 한다
    upsert(ctx.conn, "trading_calendar", [{"trade_date": date(2030, 1, 1), "is_open": True, "note": None}],
           ["trade_date"])
    raise RuntimeError("출처 응답 오류")


def _worker(redis_client, settings, pool, handlers):
    queue = JobQueue(redis_client, settings)
    queue.ensure_group()
    return queue, Worker(queue, pool, handlers, consumer="w1", retry_base_sec=0.05)


def test_job_flows_from_queue_to_db_and_run_record(redis_client, settings, pool):
    queue, worker = _worker(redis_client, settings, pool, {"demo.calendar": demo_calendar})
    queue.enqueue(Job(type="demo.calendar", params={"dates": ["2026-12-28", "2026-12-29"]}, target_date="2026-12-28"))

    assert worker.run_once(block_ms=100) == 1

    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM trading_calendar WHERE note = 'demo'").fetchone()[0] == 2
        status, total, success, target = conn.execute(
            "SELECT status, total_count, success_count, target_date FROM collection_run").fetchone()
    assert (status, total, success, target) == ("SUCCESS", 2, 2, date(2026, 12, 28))
    # ACK되어 미처리 목록이 비어 있다
    assert redis_client.xpending(settings.job_stream, settings.job_group)["pending"] == 0


def test_failed_job_retries_then_records_failure(redis_client, settings, pool):
    queue, worker = _worker(redis_client, settings, pool, {"demo.fail": always_fails})
    queue.enqueue(Job(type="demo.fail", params={"target_key": "005930"}))

    worker.run_once(block_ms=100)          # 1회차 실패 → 지연 큐
    assert redis_client.zcard(queue.delayed) == 1
    time.sleep(0.1)
    worker.run_once(block_ms=100)          # 지연 큐 → 스트림 → 2회차 실패 → 한도(2) 도달

    with pool.connection() as conn:
        runs = conn.execute("SELECT status FROM collection_run ORDER BY id").fetchall()
        failures = conn.execute("SELECT target_key, error_code, retry_count FROM collection_failure").fetchall()
        leaked = conn.execute("SELECT count(*) FROM trading_calendar").fetchone()[0]
    assert runs == [("FAILED",), ("FAILED",)]
    assert failures == [("005930", "RuntimeError", 2)]
    assert leaked == 0, "실패한 작업의 데이터는 롤백되어야 한다"
    assert redis_client.zcard(queue.delayed) == 0


def test_stalled_job_is_reclaimed_by_another_worker(redis_client, settings, pool):
    """워커가 꺼낸 뒤 죽어서 ACK가 없으면 다른 워커가 회수해 처리한다."""
    queue = JobQueue(redis_client, settings)
    queue.ensure_group()
    queue.enqueue(Job(type="demo.calendar", params={"dates": ["2026-12-30"]}))
    # 죽은 워커 흉내: 꺼내기만 하고 ACK하지 않음
    redis_client.xreadgroup(settings.job_group, "dead-worker", {settings.job_stream: ">"}, count=1)
    time.sleep(settings.job_claim_idle_ms / 1000 + 0.05)

    worker = Worker(queue, pool, {"demo.calendar": demo_calendar}, consumer="w2")
    worker.run_once(block_ms=100)

    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM trading_calendar").fetchone()[0] == 1
    assert redis_client.xpending(settings.job_stream, settings.job_group)["pending"] == 0


def test_unknown_job_type_is_recorded_not_lost(redis_client, settings, pool):
    queue, worker = _worker(redis_client, settings, pool, {})
    queue.enqueue(Job(type="no.such.job"))
    worker.run_once(block_ms=100)
    with pool.connection() as conn:
        assert conn.execute("SELECT error_code FROM collection_failure").fetchone()[0] == "UNKNOWN_JOB"
