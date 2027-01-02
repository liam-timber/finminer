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
    job = Job(type="demo.fail", params={"target_key": "005930"})
    queue.enqueue(job)

    worker.run_once(block_ms=100)          # 1회차 실패 → 지연 큐
    assert redis_client.zcard(queue.delayed) == 1
    time.sleep(0.1)
    worker.run_once(block_ms=100)          # 지연 큐 → 스트림 → 2회차 실패 → 한도(2) 도달

    with pool.connection() as conn:
        runs = conn.execute("SELECT status FROM collection_run ORDER BY id").fetchall()
        job_ids = conn.execute("SELECT DISTINCT job_id FROM collection_run").fetchall()
        failures = conn.execute("SELECT target_key, error_code, retry_count FROM collection_failure").fetchall()
        leaked = conn.execute("SELECT count(*) FROM trading_calendar").fetchone()[0]
    assert runs == [("RETRYING",), ("FAILED",)]   # 마지막 시도만 최종 실패 (#203)
    assert job_ids == [(job.id,)]                 # 재시도도 같은 작업 ID (Airflow가 마지막 행으로 결과를 본다)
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


# ── Redis 오류에 견디기 (#87) ────────────────────────────

import pytest  # noqa: E402
import redis as redis_lib  # noqa: E402

from finminer_collector.jobqueue import REDIS_SOCKET_TIMEOUT_SEC, WORKER_BLOCK_MS, connect_redis  # noqa: E402


def test_collector_redis_client_waits_longer_than_worker_block(settings):
    client = connect_redis(settings)
    timeout = client.connection_pool.connection_kwargs["socket_timeout"]
    assert timeout == REDIS_SOCKET_TIMEOUT_SEC and timeout > WORKER_BLOCK_MS / 1000 + 1
    assert client.ping()
    client.close()


def test_idle_wait_longer_than_default_timeout_does_not_fail(settings):
    """실제 증상 재현: 큐가 빈 채로 기다리는 시간이 읽기 제한을 넘으면 TimeoutError.
    connect_redis()는 읽기 제한이 길어서 같은 기다림이 정상으로 끝난다."""
    from redis.backoff import NoBackoff
    from redis.retry import Retry
    # 재시도 없이 한 번만 (redis-py 기본은 타임아웃도 몇 번 다시 시도해서 테스트가 오래 걸림)
    short = redis_lib.Redis(host=settings.redis_host, port=settings.redis_port, decode_responses=True,
                            socket_timeout=1, retry=Retry(NoBackoff(), 0))
    JobQueue(short, settings).ensure_group()
    with pytest.raises(redis_lib.exceptions.TimeoutError):
        short.xreadgroup(settings.job_group, "w-short", {settings.job_stream: ">"}, count=1, block=1500)
    short.close()

    client = connect_redis(settings)
    assert client.xreadgroup(settings.job_group, "w-ok", {settings.job_stream: ">"}, count=1, block=1500) == []
    client.close()


def test_worker_rejects_client_whose_timeout_is_not_longer_than_block(redis_client, settings, pool):
    # conftest의 redis_client는 redis-py 기본값(socket_timeout 5초) = 서버에서 죽던 조합
    worker = Worker(JobQueue(redis_client, settings), pool, {}, consumer="w1")
    with pytest.raises(ValueError):
        worker.run_forever(block_ms=5000)


def test_worker_survives_redis_errors_and_keeps_running(settings, pool):
    client = connect_redis(settings)
    sleeps: list[float] = []
    worker = Worker(JobQueue(client, settings), pool, {}, consumer="w1", sleep=sleeps.append)
    errors = [redis_lib.exceptions.TimeoutError("Timeout reading from redis:6379"),
              redis_lib.exceptions.ConnectionError("Connection reset by peer"),
              redis_lib.exceptions.ConnectionError("Connection refused")]
    calls = []

    def flaky_run_once(block_ms=1000, count=10):
        calls.append(block_ms)
        if errors:
            raise errors.pop(0)
        worker.stop()  # 복구 뒤 한 번 정상 처리하고 끝
        return 0

    worker.run_once = flaky_run_once
    worker.run_forever()
    assert len(calls) == 4
    assert sleeps == [1, 2, 4]  # 지수 백오프
    client.close()


def test_follow_up_is_enqueued_after_success_only(redis_client, settings, pool):
    """일봉이 끝나면 수정주가 계수를 잇는 것처럼 (#20): 성공·커밋 뒤에 같은 params로, then은 빼고."""
    queue, worker = _worker(redis_client, settings, pool, {
        "demo.calendar": demo_calendar, "demo.fail": always_fails, "demo.next": demo_calendar})
    queue.enqueue(Job(type="demo.calendar", target_date="2026-12-28",
                      params={"dates": ["2026-12-28"], "then": ["demo.next", "demo.unknown"], "_retry_failures": {"*": [1]}}))
    queue.enqueue(Job(type="demo.fail", params={"target_key": "x", "then": ["demo.next"]}))
    worker.run_once(block_ms=100)

    jobs = [Job.from_json(f["job"]) for _, f in redis_client.xrange(settings.job_stream)]
    follow = [j for j in jobs if j.type == "demo.next"]
    assert len(follow) == 1                                   # 실패한 작업은 잇지 않음, 등록 안 된 종류는 건너뜀
    assert follow[0].params == {"dates": ["2026-12-28"]} and follow[0].target_date == "2026-12-28"

    worker.run_once(block_ms=100)                             # 이어진 작업은 then이 없어 다시 잇지 않는다
    after = [Job.from_json(f["job"]) for _, f in redis_client.xrange(settings.job_stream)]
    assert sum(j.type == "demo.next" for j in after) == 1


def test_run_record_duration_is_real(redis_client, settings, pool):
    """finished_at은 실제 끝난 시각 (now()는 트랜잭션 시작 시각이라 소요 시간이 0으로 찍혔다)."""
    def slow(ctx, params):
        time.sleep(0.3)
        return JobResult(total_count=1, success_count=1)

    queue, worker = _worker(redis_client, settings, pool, {"demo.slow": slow})
    queue.enqueue(Job(type="demo.slow"))
    worker.run_once(block_ms=100)
    with pool.connection() as conn:
        took = conn.execute("SELECT extract(epoch FROM finished_at - started_at) FROM collection_run").fetchone()[0]
    assert float(took) >= 0.3


def test_long_running_job_is_not_reclaimed_by_idle_worker(redis_client, settings, pool):
    """처리 중에는 heartbeat로 idle을 되돌려, 놀던 워커가 회수해 중복 실행하지 않는다 (#20: 매일 작업 50분 > 회수 기준 5분)."""
    import threading

    calls = []

    def long_job(ctx, params):
        calls.append(ctx.run_id)
        time.sleep(settings.job_claim_idle_ms / 1000 * 4)   # 회수 기준의 4배
        return JobResult(total_count=1, success_count=1)

    queue = JobQueue(redis_client, settings)
    queue.ensure_group()
    queue.enqueue(Job(type="demo.long"))
    busy = Worker(queue, pool, {"demo.long": long_job}, consumer="busy")
    idle = Worker(queue, pool, {"demo.long": long_job}, consumer="idle")

    t = threading.Thread(target=busy.run_once, kwargs={"block_ms": 100})
    t.start()
    time.sleep(settings.job_claim_idle_ms / 1000 * 1.5)   # 회수 기준을 넘긴 뒤
    assert idle.run_once(block_ms=50) == 0                # 놀던 워커가 가져가지 않는다
    t.join()
    assert len(calls) == 1
    assert redis_client.xpending(settings.job_stream, settings.job_group)["pending"] == 0


def test_waiting_jobs_are_not_held_and_double_processed(redis_client, settings, pool):
    """한 워커가 여러 개를 가져가 쥐고 있으면, 기다리는 작업이 5분 뒤 다른 워커에게 회수돼 두 번 처리된다 (#20 실측 12% 중복).
    한 번에 1개만 가져오면 기다리는 작업은 다른 워커가 새 작업으로 가져가 각각 한 번씩만 처리된다."""
    import threading

    processed = []

    def long_job(ctx, params):
        processed.append(params["n"])
        time.sleep(settings.job_claim_idle_ms / 1000 * 3)
        return JobResult(total_count=1, success_count=1)

    queue = JobQueue(redis_client, settings)
    queue.ensure_group()
    for n in range(3):
        queue.enqueue(Job(type="demo.long", params={"n": n}))
    a = Worker(queue, pool, {"demo.long": long_job}, consumer="a")
    b = Worker(queue, pool, {"demo.long": long_job}, consumer="b")

    deadline = time.monotonic() + settings.job_claim_idle_ms / 1000 * 3 * 3 + 1   # 3개를 한 워커가 다 해도 끝날 시간

    def drain(worker):
        while time.monotonic() < deadline:   # 놀던 워커도 계속 확인한다 (실제 워커처럼)
            worker.run_once(block_ms=50)

    threads = [threading.Thread(target=drain, args=(w,)) for w in (a, b)]
    for t in threads:
        t.start()
        time.sleep(0.05)
    for t in threads:
        t.join()
    assert sorted(processed) == [0, 1, 2]                    # 중복 없음
    assert redis_client.xpending(settings.job_stream, settings.job_group)["pending"] == 0


def test_priority_queue_runs_before_backfill(redis_client, settings, pool):
    """#123: 백필이 먼저 쌓여 있어도 매일·예약 작업(우선 큐)을 먼저 처리한다. 재시도·이어 넣기는 원래 큐로."""
    order = []

    def record(ctx, params):
        order.append(params["name"])
        return JobResult(total_count=1, success_count=1)

    def fail_once(ctx, params):
        order.append(params["name"])
        raise RuntimeError("일시 오류")

    high = JobQueue(redis_client, settings)
    low = JobQueue(redis_client, settings, settings.job_backfill_stream)
    for q in (high, low):
        q.ensure_group()
    handlers = {"demo.rec": record, "demo.fail": fail_once, "demo.next": record}
    worker = Worker(high, pool, handlers, backfill_queue=low, consumer="w", retry_base_sec=60)

    low.enqueue(Job(type="demo.rec", params={"name": "백필1", "then": ["demo.next"]}))
    low.enqueue(Job(type="demo.fail", params={"name": "백필실패"}))
    high.enqueue(Job(type="demo.rec", params={"name": "매일"}))

    assert worker.run_once(block_ms=50) == 1
    assert order == ["매일"]                                    # 나중에 넣었어도 우선 큐가 먼저
    worker.run_once(block_ms=50)
    worker.run_once(block_ms=50)
    assert order == ["매일", "백필1", "백필실패"]
    # 이어 넣기·재시도는 백필 큐 쪽으로 (우선 큐를 차지하지 않음)
    assert [Job.from_json(f["job"]).type for _, f in redis_client.xrange(low.stream)][-1] == "demo.next"
    assert redis_client.zcard(low.delayed) == 1 and redis_client.zcard(high.delayed) == 0
    for q in (high, low):
        assert redis_client.xpending(q.stream, settings.job_group)["pending"] == 0


def test_backfill_queue_has_its_own_stream_and_delayed_set(redis_client, settings):
    low = JobQueue(redis_client, settings, settings.job_backfill_stream)
    high = JobQueue(redis_client, settings)
    assert (low.stream, low.delayed) == ("job:test:backfill", "job:test:backfill:delayed")
    assert (high.stream, high.delayed) == ("job:test", "job:test:delayed")
