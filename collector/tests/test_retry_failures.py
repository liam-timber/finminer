"""실패 재수집 (#84): 큐 → 워커 → collection_failure 해결·횟수 갱신까지 실제 PostgreSQL·Redis로 확인.

데모 핸들러는 테스트 안에만 둔다.
"""

import time

import pytest

from finminer_collector import retry_failures
from finminer_collector.jobqueue import Job, JobContext, JobQueue, JobResult, Worker
from finminer_collector.retry_failures import JOB_TYPE as RETRY_JOB

FAILING: set[str] = set()
CALLS: list[dict] = []


def per_target(ctx: JobContext, params: dict) -> JobResult:
    """ls.investor_flow처럼 종목마다 실패를 남기고 계속하는 작업."""
    CALLS.append(params)
    ok = 0
    for code in params["stock_codes"]:
        if code in FAILING:
            ctx.record_failure(code, tr_id="t0000", error_code="LsRetryableError", error_message=f"{code} 실패")
        else:
            ctx.resolve(code)
            ok += 1
    return JobResult(total_count=len(params["stock_codes"]), success_count=ok)


def whole(ctx: JobContext, params: dict) -> JobResult:
    CALLS.append(params)
    if "WHOLE" in FAILING:
        raise RuntimeError("출처 점검 중")
    return JobResult(total_count=1, success_count=1)


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    FAILING.clear()
    CALLS.clear()
    monkeypatch.setitem(retry_failures.TARGET_PARAMS, "demo.per_target", "stock_codes")


@pytest.fixture()
def env(redis_client, settings, pool):
    queue = JobQueue(redis_client, settings)
    queue.ensure_group()
    handlers = {"demo.per_target": per_target, "demo.whole": whole, RETRY_JOB: retry_failures.handle}
    worker = Worker(queue, pool, handlers, consumer="w1", retry_base_sec=0.05)

    def drain():
        """큐가 빌 때까지 처리 (지연 큐 포함)."""
        for _ in range(20):
            if worker.run_once(block_ms=50) == 0 and redis_client.zcard(queue.delayed) == 0:
                return
            time.sleep(0.06)

    return queue, drain


def failures(pool):
    with pool.connection() as conn:
        return conn.execute(
            "SELECT target_key, retry_count, resolved_at IS NOT NULL, error_message FROM collection_failure ORDER BY id"
        ).fetchall()


def test_per_target_failures_are_recollected_and_resolved(env, pool, redis_client):
    queue, drain = env
    FAILING.update({"B", "C"})
    queue.enqueue(Job(type="demo.per_target", params={"stock_codes": ["A", "B", "C"], "from": "2026-12-01"},
                      target_date="2026-12-21"))
    drain()
    assert failures(pool) == [("B", 0, False, "B 실패"), ("C", 0, False, "C 실패")]

    # 1차 재수집: B는 성공, C는 또 실패 → 새 행 없이 C의 횟수만 오름
    FAILING.discard("B")
    queue.enqueue(Job(type=RETRY_JOB))
    drain()
    retry_call = CALLS[-1]
    assert retry_call["stock_codes"] == ["B", "C"]              # 실패한 종목만
    assert retry_call["from"] == "2026-12-01"                    # 원래 조건 그대로
    assert "_attempt" not in retry_call
    assert failures(pool) == [("B", 0, True, "B 실패"), ("C", 1, False, "C 실패")]

    # 아직 대기 표시가 남아 있으면 같은 실패를 다시 넣지 않는다
    calls_before = len(CALLS)
    queue.enqueue(Job(type=RETRY_JOB))
    drain()
    assert len(CALLS) == calls_before

    # 대기 표시가 풀린 뒤 성공하면 해결
    for key in redis_client.scan_iter("job:retry:failure:*"):
        redis_client.delete(key)
    FAILING.clear()
    queue.enqueue(Job(type=RETRY_JOB))
    drain()
    assert [row[2] for row in failures(pool)] == [True, True]
    with pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM collection_failure").fetchone()[0] == 2


def test_whole_job_failure_is_requeued_with_same_params(env, pool, redis_client):
    queue, drain = env
    FAILING.add("WHOLE")
    queue.enqueue(Job(type="demo.whole", params={"x": 1}, target_date="2026-12-21"))
    drain()  # 워커 재시도 한도(2) 초과 → 작업 전체 실패 1행
    assert [(r[1], r[2]) for r in failures(pool)] == [(2, False)]

    # 또 실패하면 새 행 없이 횟수만
    queue.enqueue(Job(type=RETRY_JOB))
    drain()
    assert [(r[1], r[2]) for r in failures(pool)] == [(3, False)]

    for key in redis_client.scan_iter("job:retry:failure:*"):
        redis_client.delete(key)
    FAILING.clear()
    queue.enqueue(Job(type=RETRY_JOB))
    drain()
    assert [(r[1], r[2]) for r in failures(pool)] == [(3, True)]
    assert CALLS[-1]["x"] == 1
    with pool.connection() as conn:
        target = conn.execute(
            "SELECT target_date FROM collection_run WHERE job_name = 'demo.whole' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert target.isoformat() == "2026-12-21"


def test_exhausted_and_unretryable_failures_are_left_alone(env, pool):
    queue, drain = env
    with pool.connection() as conn:
        run_id = conn.execute(
            "INSERT INTO collection_run (job_name, status) VALUES ('demo.per_target', 'FAILED') RETURNING id").fetchone()[0]
        conn.execute("""INSERT INTO collection_failure (run_id, target_key, tr_id, error_code, retry_count)
                        VALUES (%s, 'A', 't0000', 'LsRetryableError', 5),
                               (%s, 'B', NULL, 'UNKNOWN_JOB', 0)""", (run_id, run_id))
    queue.enqueue(Job(type=RETRY_JOB))
    drain()
    assert CALLS == []
    with pool.connection() as conn:
        total = conn.execute(
            "SELECT total_count FROM collection_run WHERE job_name = %s", (RETRY_JOB,)).fetchone()[0]
    assert total == 0
