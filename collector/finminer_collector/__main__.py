"""실행: collector/에서

    uv run python -m finminer_collector worker
    uv run python -m finminer_collector enqueue <작업종류> --params '{"key": "value"}' --target-date 2026-12-21
"""

import argparse
import json
import signal

import redis

from .config import get_settings
from .db import create_pool
from .jobs import HANDLERS
from .log import setup_logging
from .jobqueue import Job, JobQueue, Worker


def _redis_client(settings):
    return redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password.get_secret_value() or None,
        decode_responses=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="finminer_collector")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("worker", help="작업 큐 워커 실행")
    enq = sub.add_parser("enqueue", help="작업 넣기")
    enq.add_argument("type")
    enq.add_argument("--params", default="{}")
    enq.add_argument("--target-date")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.secret_values())
    client = _redis_client(settings)
    queue = JobQueue(client, settings)

    if args.command == "enqueue":
        job = Job(type=args.type, params=json.loads(args.params), target_date=args.target_date)
        print(queue.enqueue(job))
        return

    pool = create_pool(settings.postgres_conninfo())
    worker = Worker(queue, pool, HANDLERS)
    signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    try:
        worker.run_forever()
    finally:
        pool.close()


if __name__ == "__main__":
    main()
