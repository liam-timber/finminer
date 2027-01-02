"""Redis Streams 작업 큐.

- 작업은 JSON 하나 ({"id", "type", "params", "target_date", "attempt"}). Kotlin API도 같은 형식으로 XADD할 수 있다.
- 워커는 컨슈머 그룹으로 나눠 가져가고, 처리가 끝나야 XACK한다.
  꺼낸 뒤 워커가 죽으면 ACK가 없어 미처리 목록(PEL)에 남고, job_claim_idle_ms가 지나면 다른 워커가 회수한다.
- 처리 중에는 job_claim_idle_ms의 1/3마다 그 메시지를 자기에게 다시 XCLAIM(JUSTID)해 idle을 0으로 만든다 (heartbeat).
  그래서 5분 넘게 걸리는 작업(매일 일봉·수급 약 50분)을 살아 있는 다른 워커가 회수해 중복 실행하지 않는다.
  (#20에서 발견: 놀던 워커가 5분 뒤 같은 작업을 가져가 두 번 돌고, 두 번째는 첫 실행의 잠금을 기다렸다)
- 작업이 실패하면 지수 백오프로 지연 큐(ZSET)에 넣고, 때가 되면 스트림으로 다시 옮긴다.
  job_max_attempts를 넘기면 collection_run FAILED + collection_failure를 남기고 끝낸다.
- 대상 하나(종목·회사)짜리 작업은 데이터와 실행 기록(SUCCESS)을 같은 트랜잭션으로 커밋한다.
  대상을 여러 개 처리하는 작업은 대상마다 커밋한다 (JobContext.checkpoint, #133). 끊겨도 처리한 대상은 남고
  (저장은 멱등이라 다시 돌아도 결과가 같음), 실패한 대상이 쓰다 만 행만 버린다 (discard).
- 실패 재수집 작업(#84)이 넣은 작업은 params["_retry_failures"] = {대상: [collection_failure id]}를 가진다.
  대상 "*"는 작업 전체. 성공하면 그 실패를 해결 처리하고, 또 실패하면 새 행 대신 원래 행의 retry_count를 올린다.
- 큐 두 개 (#123): 매일·예약·재수집 작업은 job_stream(job:collect, 우선), 종목별 백필은 job_backfill_stream(job:backfill).
  워커는 우선 큐를 먼저 보고(기다리지 않음), 비어 있을 때만 백필 큐에서 가져온다. 긴 백필이 쌓여도 매일 수집이 밀리지 않는다.
  재시도·heartbeat·ACK·이어 넣기는 작업이 온 큐 그대로.
- 이어서 할 작업: params["then"] = [작업 종류, ...]. 작업이 성공해 데이터가 커밋된 뒤에 같은 params(then·재수집 표시 제외)와
  target_date로 그 작업들을 넣는다. 예: 일봉(ls.daily_price)이 끝난 뒤 수정주가 계수(ls.price_adjustment, #20).
  이어진 작업에는 then이 없어 다시 잇지 않는다. 실패해 포기한 작업은 잇지 않는다.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any

import redis
from psycopg_pool import ConnectionPool

from . import runs
from .config import Settings
from .log import add_log_context, log_context

log = logging.getLogger(__name__)

FIELD = "job"
ERROR_MESSAGE_LIMIT = 2000
# 큐가 비었을 때 새 작업을 기다리는 시간. Redis 클라이언트 읽기 제한(socket_timeout)보다 확실히 짧아야 한다 (#87)
WORKER_BLOCK_MS = 5000
REDIS_SOCKET_TIMEOUT_SEC = 30
REDIS_ERROR_MAX_BACKOFF_SEC = 30
KST = ZoneInfo("Asia/Seoul")
RETRY_FAILURES_PARAM = "_retry_failures"
THEN_PARAM = "then"
WHOLE_JOB = "*"

# 만기가 된 지연 작업을 스트림으로 옮긴다. 꺼내기와 넣기를 한 번에 해서 중간에 작업이 사라지지 않게 한다.
# KEYS[1]=지연 ZSET, KEYS[2]=스트림 / ARGV: now_ms, maxlen, field, limit
_PROMOTE_DUE_LUA = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[4]))
for _, member in ipairs(due) do
  redis.call('XADD', KEYS[2], 'MAXLEN', '~', ARGV[2], '*', ARGV[3], member)
  redis.call('ZREM', KEYS[1], member)
end
return #due
"""


@dataclass
class Job:
    type: str
    params: dict[str, Any] = field(default_factory=dict)
    target_date: str | None = None  # ISO 날짜. collection_run.target_date
    attempt: int = 1
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str | bytes) -> Job:
        data = json.loads(raw)
        return cls(
            type=data["type"],
            params=data.get("params") or {},
            target_date=data.get("target_date"),
            attempt=int(data.get("attempt", 1)),
            id=data.get("id") or uuid.uuid4().hex,
        )

    @property
    def target_date_value(self) -> date | None:
        return date.fromisoformat(self.target_date) if self.target_date else None


@dataclass
class JobResult:
    total_count: int | None = None
    success_count: int | None = None


class DeferJob(Exception):
    """작업을 실패로 치지 않고 delay_sec 뒤로 미룬다 (#135, 예: DART 일일 호출 예산 초과).
    시도 횟수를 늘리지 않고, 실패 기록(collection_failure)도 남기지 않는다. 앞서 커밋한 대상은 남는다 (#133)."""

    def __init__(self, reason: str, delay_sec: float) -> None:
        super().__init__(reason)
        self.reason = reason
        self.delay_sec = delay_sec


def seconds_until_kst(hour: int, minute: int = 0, now: datetime | None = None) -> float:
    """다음 KST hour:minute까지 남은 초 (지났으면 다음 날)."""
    now = now or datetime.now(KST)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


class JobContext:
    """핸들러에 넘기는 실행 환경. 대상을 여러 개 처리하는 작업은 대상마다 checkpoint()로 커밋한다 (#133)."""

    def __init__(self, conn, run_id: int, job: Job, redis_client: redis.Redis, settings: Settings,
                 *, backfill: bool = False) -> None:
        self.conn = conn
        self.run_id = run_id
        self.job = job
        self.redis = redis_client
        self.settings = settings
        self.backfill = backfill   # 백필 큐(job:backfill)에서 꺼낸 작업 (#179: DART 예산을 낮게)

    def record_failure(self, target_key: str, *, tr_id: str | None = None,
                       error_code: str | None = None, error_message: str | None = None) -> None:
        """종목 하나처럼 작업 일부가 실패했을 때. 작업 전체는 계속 진행한다.
        재수집 중인 대상이면 새 행 대신 원래 실패 행의 retry_count를 올린다."""
        retry_ids = retry_failure_ids(self.job, target_key)
        if retry_ids:
            runs.bump_failures(self.conn, retry_ids, error_code=error_code, error_message=_truncate(error_message))
            return
        runs.record_failure(self.conn, self.run_id, target_key, tr_id=tr_id,
                            error_code=error_code, error_message=_truncate(error_message))

    def resolve(self, target_key: str) -> None:
        """대상 하나를 성공적으로 수집했을 때. 재수집 중인 대상이면 원래 실패를 해결 처리한다."""
        runs.resolve_failures(self.conn, retry_failure_ids(self.job, target_key))

    def checkpoint(self) -> None:
        """대상(종목·회사) 하나를 끝낼 때마다 커밋한다 (#133). 긴 작업이 끊겨도 처리한 대상은 남고,
        같은 행을 고치는 다른 작업이 커밋을 오래 기다리지 않는다. 저장은 멱등이라 다시 돌아도 결과가 같다."""
        self.conn.commit()

    def discard(self) -> None:
        """실패한 대상이 쓰다 만 행을 버린다 (DB 오류로 트랜잭션이 깨졌어도 다음 대상을 계속할 수 있게)."""
        self.conn.rollback()


def retry_failure_ids(job: Job, target_key: str | None = None) -> list[int]:
    """재수집 작업이 가리키는 collection_failure id. target_key가 없으면 전부."""
    mapping = job.params.get(RETRY_FAILURES_PARAM) or {}
    if target_key is None:
        return sorted({int(i) for ids in mapping.values() for i in ids})
    return [int(i) for i in mapping.get(target_key, [])]


Handler = Callable[[JobContext, dict[str, Any]], JobResult]


def _truncate(message: str | None) -> str | None:
    if message is None:
        return None
    return message if len(message) <= ERROR_MESSAGE_LIMIT else message[:ERROR_MESSAGE_LIMIT] + "…"


class JobQueue:
    def __init__(self, client: redis.Redis, settings: Settings, stream: str | None = None) -> None:
        self.client = client
        self.settings = settings
        self.stream = stream or settings.job_stream
        self.delayed = f"{self.stream}:delayed"
        self._promote = client.register_script(_PROMOTE_DUE_LUA)

    def enqueue(self, job: Job) -> str:
        return self.client.xadd(
            self.stream, {FIELD: job.to_json()}, maxlen=self.settings.job_stream_maxlen, approximate=True
        )

    def schedule(self, job: Job, delay_sec: float) -> None:
        due_ms = int((time.time() + delay_sec) * 1000)
        self.client.zadd(self.delayed, {job.to_json(): due_ms})

    def promote_due(self, limit: int = 100) -> int:
        return int(self._promote(
            keys=[self.delayed, self.stream],
            args=[int(time.time() * 1000), self.settings.job_stream_maxlen, FIELD, limit],
        ))

    def ensure_group(self) -> None:
        try:
            self.client.xgroup_create(self.stream, self.settings.job_group, id="0", mkstream=True)
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise


def connect_redis(settings: Settings) -> redis.Redis:
    """수집기가 쓰는 Redis 클라이언트. 읽기 제한을 워커의 기다림(block)보다 길게 명시한다.
    redis-py 8 기본값(socket_timeout=5초)은 block 5초와 같아서, 큐가 비면 응답이 조금만 늦어도 타임아웃이 난다 (#87)."""
    return redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password.get_secret_value() or None,
        decode_responses=True,
        socket_timeout=REDIS_SOCKET_TIMEOUT_SEC,
        socket_connect_timeout=5,
        socket_keepalive=True,
        health_check_interval=30,
    )


class _Heartbeat:
    """작업을 처리하는 동안 메시지 idle을 주기적으로 0으로 되돌린다. 다른 컨슈머가 이미 가져갔으면 멈춘다."""

    def __init__(self, client: redis.Redis, stream: str, group: str, consumer: str, message_id, interval_sec: float):
        self.client, self.stream, self.group, self.consumer = client, stream, group, consumer
        self.message_id = message_id
        self.interval_sec = interval_sec
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"heartbeat-{message_id}", daemon=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_sec):
            try:
                pending = self.client.xpending_range(self.stream, self.group, min=self.message_id, max=self.message_id,
                                                     count=1)
                if not pending:  # 이미 ACK됨 (작업이 막 끝남)
                    return
                if pending[0].get("consumer") != self.consumer:
                    log.warning("처리 중인 작업을 다른 워커가 가져감: %s", self.message_id,
                                extra={"event": "heartbeat_lost"})
                    return
                self.client.xclaim(self.stream, self.group, self.consumer, min_idle_time=0,
                                   message_ids=[self.message_id], justid=True)
            except redis.exceptions.RedisError as e:  # 한 번 실패해도 다음 주기에 다시 (idle 한도 안에 3번 기회)
                log.warning("heartbeat 실패 %s: %s", self.message_id, e, extra={"event": "heartbeat_error"})


def default_consumer_name() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


class Worker:
    def __init__(
        self,
        queue: JobQueue,
        pool: ConnectionPool,
        handlers: dict[str, Handler],
        *,
        backfill_queue: JobQueue | None = None,
        consumer: str | None = None,
        retry_base_sec: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.queue = queue                    # 우선 (매일·예약·재수집)
        self.backfill_queue = backfill_queue  # 우선 큐가 비었을 때만
        self.queues = [queue] + ([backfill_queue] if backfill_queue else [])
        self.pool = pool
        self.handlers = handlers
        self.consumer = consumer or default_consumer_name()
        self.retry_base_sec = retry_base_sec
        self.settings = queue.settings
        self._stopping = False
        self._sleep = sleep

    # ── 루프 ─────────────────────────────────────────────

    def run_forever(self, block_ms: int = WORKER_BLOCK_MS) -> None:
        """작업을 계속 처리한다. Redis 연결 끊김·타임아웃으로는 죽지 않고 잠깐 쉬었다 다시 한다 (#87).
        처리 중이던 작업은 ACK가 안 돼 미처리 목록에 남고, 다시 연결되면 회수해 처리한다."""
        self._check_block_vs_timeout(block_ms)
        group_ready = False
        redis_errors = 0
        log.info("worker %s 시작 (stream=%s, group=%s)", self.consumer, ", ".join(q.stream for q in self.queues),
                 self.settings.job_group)
        while not self._stopping:
            try:
                if not group_ready:
                    for q in self.queues:
                        q.ensure_group()
                    group_ready = True
                self.run_once(block_ms=block_ms)
                if redis_errors:
                    log.info("Redis 연결 복구 (%d번 실패 뒤)", redis_errors, extra={"event": "redis_recovered", "count": redis_errors})
                redis_errors = 0
            except (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError) as e:
                redis_errors += 1
                delay = min(REDIS_ERROR_MAX_BACKOFF_SEC, 2 ** min(redis_errors - 1, 5))
                log.warning("Redis 오류, %d초 뒤 다시 시도 (%d번째): %s: %s", delay, redis_errors, type(e).__name__, e,
                            extra={"event": "redis_error", "error_code": type(e).__name__, "delay_sec": delay,
                                   "count": redis_errors})
                self._sleep(delay)

    def _check_block_vs_timeout(self, block_ms: int) -> None:
        timeout = self.queue.client.connection_pool.connection_kwargs.get("socket_timeout")
        if timeout is not None and timeout <= block_ms / 1000 + 1:
            raise ValueError(f"Redis socket_timeout({timeout}s)이 워커 block({block_ms}ms)보다 충분히 길어야 합니다. "
                             "connect_redis()로 클라이언트를 만드세요")

    def stop(self) -> None:
        self._stopping = True

    def run_once(self, block_ms: int = 1000, count: int = 1) -> int:
        """지연 작업 옮기기 → 멈춘 작업 회수 → 새 작업 처리. 처리한 작업 수를 돌려준다.

        한 번에 1개만 가져온다 (count=1). 여러 개를 가져오면 처리 중인 1개만 heartbeat가 지켜 주고,
        나머지는 이 워커의 미처리 목록에서 기다리다 5분 뒤 다른 워커에게 회수돼 두 번 처리된다
        (#20 실측: 기준가 백필 성공 494건 중 57건 중복, 12/23 수급 작업 두 번 실행).

        큐마다 (멈춘 작업 회수 → 새 작업) 순서로, 우선 큐(매일 수집)를 백필 큐보다 먼저 본다.
        하나라도 처리했으면 돌아가서 다음 번에 다시 우선 큐부터 본다.
        우선 큐는 기다리지 않고 확인만 하고, 마지막 큐(백필, 없으면 우선 큐)에서만 block_ms 동안 기다린다.
        """
        for q in self.queues:
            q.promote_due()
        for i, q in enumerate(self.queues):
            if processed := self._reclaim_stalled(q, count):
                return processed
            last = i == len(self.queues) - 1
            response = q.client.xreadgroup(
                self.settings.job_group, self.consumer, {q.stream: ">"}, count=count, block=block_ms if last else None
            )
            processed = 0
            for _stream, messages in response or []:
                for message_id, fields in messages:
                    self._handle(q, message_id, fields)
                    processed += 1
            if processed:
                return processed
        return 0

    def _reclaim_stalled(self, q: JobQueue, count: int) -> int:
        """ACK 없이 오래 멈춘 작업(워커가 죽은 경우)을 가져와 처리한다."""
        _next, claimed, _deleted = q.client.xautoclaim(
            q.stream, self.settings.job_group, self.consumer,
            min_idle_time=self.settings.job_claim_idle_ms, start_id="0-0", count=count,
        )
        for message_id, fields in claimed:
            log.warning("멈춘 작업 회수: %s %s", q.stream, message_id)
            self._handle(q, message_id, fields)
        return len(claimed)

    # ── 작업 하나 처리 ───────────────────────────────────

    def _handle(self, q: JobQueue, message_id, fields) -> None:
        raw = fields.get(FIELD) if isinstance(fields, dict) else None
        if raw is None:
            raw = fields.get(FIELD.encode()) if isinstance(fields, dict) else None
        try:
            job = Job.from_json(raw)
        except Exception:
            log.error("작업 메시지를 해석할 수 없어 버림: %s", message_id)
            self._ack(q, message_id)
            return

        with log_context(job_type=job.type, job_id=job.id, attempt=job.attempt):
            self._run(q, job, message_id)

    def _run(self, q: JobQueue, job: Job, message_id) -> None:
        handler = self.handlers.get(job.type)
        if handler is None:
            self._fail_permanently(job, f"등록되지 않은 작업 종류: {job.type}")
            self._ack(q, message_id)
            return
        interval = self.settings.job_claim_idle_ms / 1000 / 3
        with _Heartbeat(q.client, q.stream, self.settings.job_group, self.consumer, message_id, interval):
            self._run_handler(q, job, handler, message_id)

    def _run_handler(self, q: JobQueue, job: Job, handler: Handler, message_id) -> None:

        run_id: int | None = None
        started = time.monotonic()
        try:
            with self.pool.connection() as conn:
                run_id = runs.start_run(conn, job.type, job.target_date_value, job.params | {"_attempt": job.attempt},
                                        job_id=job.id)
                conn.commit()  # RUNNING 상태를 바로 보이게
                add_log_context(run_id=run_id)
                log.info("작업 시작 %s (target_date=%s)", job.type, job.target_date, extra={"event": "job_start"})

                ctx = JobContext(conn, run_id, job, q.client, self.settings,
                                 backfill=self.backfill_queue is not None and q is self.backfill_queue)
                result = handler(ctx, job.params) or JobResult()
                runs.resolve_failures(conn, retry_failure_ids(job, WHOLE_JOB))
                runs.finish_run(conn, run_id, status="SUCCESS",
                                total_count=result.total_count, success_count=result.success_count)
                conn.commit()  # 데이터와 SUCCESS 기록을 함께 확정
            log.info("작업 완료 %s (run=%s)", job.type, run_id, extra={
                "event": "job_done", "status": "SUCCESS", "duration_ms": int((time.monotonic() - started) * 1000),
                "total_count": result.total_count, "success_count": result.success_count})
        except DeferJob as e:
            self._on_defer(q, job, run_id, e, started)
        except Exception as e:  # noqa: BLE001 - 핸들러 오류는 전부 재시도 대상
            self._on_error(q, job, run_id, e, started)
        else:
            self._enqueue_follow_ups(q, job)  # 커밋 뒤: 이어진 작업이 이 작업의 데이터를 읽을 수 있게
        finally:
            self._ack(q, message_id)

    def _enqueue_follow_ups(self, q: JobQueue, job: Job) -> None:
        follow_ups = job.params.get(THEN_PARAM) or []
        if isinstance(follow_ups, str):
            follow_ups = [follow_ups]
        params = {k: v for k, v in job.params.items() if k not in (THEN_PARAM, RETRY_FAILURES_PARAM)}
        for job_type in follow_ups:
            if job_type not in self.handlers:
                log.error("이어서 할 작업이 등록되지 않음: %s (%s 뒤)", job_type, job.type,
                          extra={"event": "follow_up_unknown", "kind": job_type})
                continue
            q.enqueue(Job(type=job_type, params=params, target_date=job.target_date))  # 원래 작업과 같은 큐
            log.info("이어서 넣음 %s (%s 뒤)", job_type, job.type, extra={"event": "follow_up_enqueued", "kind": job_type})

    def _on_error(self, q: JobQueue, job: Job, run_id: int | None, error: Exception, started: float) -> None:
        message = _truncate(f"{type(error).__name__}: {error}")
        log.warning("작업 실패 %s %s (attempt %d/%d): %s",
                    job.type, job.id, job.attempt, self.settings.job_max_attempts, message, extra={
                        "event": "job_done", "status": "FAILED", "error_code": type(error).__name__,
                        "duration_ms": int((time.monotonic() - started) * 1000)})
        last = job.attempt >= self.settings.job_max_attempts
        with self.pool.connection() as conn:
            if run_id is not None:   # 마지막 시도만 FAILED, 그 전은 다시 시도할 예정이라 RETRYING (#203)
                runs.finish_run(conn, run_id, status="FAILED" if last else "RETRYING", error_message=message)
                if last:
                    retry_ids = retry_failure_ids(job)
                    if retry_ids:  # 재수집 작업 전체가 실패: 원래 실패 행들의 횟수만 올린다
                        runs.bump_failures(conn, retry_ids, error_code=type(error).__name__, error_message=message)
                    else:
                        runs.record_failure(conn, run_id, _target_key(job), error_code=type(error).__name__,
                                            error_message=message, retry_count=job.attempt)
            conn.commit()
        if last:
            log.error("재시도 한도 초과, 포기: %s %s", job.type, job.id, extra={"event": "job_gave_up"})
            return
        delay = self.retry_base_sec * (2 ** (job.attempt - 1))
        retry = Job(type=job.type, params=job.params, target_date=job.target_date,
                    attempt=job.attempt + 1, id=job.id)
        q.schedule(retry, delay)  # 원래 큐의 지연 목록으로

    def _on_defer(self, q: JobQueue, job: Job, run_id: int | None, deferred: DeferJob, started: float) -> None:
        """실패가 아니라 미룸: 같은 시도 횟수로 지연 큐에. 실패 기록은 남기지 않고 실행 기록은 DEFERRED (#203)."""
        log.warning("작업 미룸 %s %s: %s (%.0f분 뒤)", job.type, job.id, deferred.reason, deferred.delay_sec / 60, extra={
            "event": "job_deferred", "delay_sec": round(deferred.delay_sec),
            "duration_ms": int((time.monotonic() - started) * 1000)})
        if run_id is not None:
            with self.pool.connection() as conn:
                runs.finish_run(conn, run_id, status="DEFERRED", error_message=_truncate(f"미룸: {deferred.reason}"))
                conn.commit()
        q.schedule(Job(type=job.type, params=job.params, target_date=job.target_date, attempt=job.attempt, id=job.id),
                   deferred.delay_sec)

    def _fail_permanently(self, job: Job, message: str) -> None:
        log.error("%s (%s)", message, job.id)
        with self.pool.connection() as conn:
            run_id = runs.start_run(conn, job.type, job.target_date_value, job.params, job_id=job.id)
            runs.finish_run(conn, run_id, status="FAILED", error_message=message)
            runs.record_failure(conn, run_id, _target_key(job), error_code="UNKNOWN_JOB", error_message=message)
            conn.commit()

    def _ack(self, q: JobQueue, message_id) -> None:
        q.client.xack(q.stream, self.settings.job_group, message_id)


def _target_key(job: Job) -> str:
    key = job.params.get("target_key") or job.target_date or job.type
    return str(key)[:100]
