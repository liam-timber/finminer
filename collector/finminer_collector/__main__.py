"""실행: collector/에서 (서버에서는 컨테이너 안에서 같은 명령, scripts/enqueue.sh 참고)

    uv run python -m finminer_collector worker
    uv run python -m finminer_collector enqueue <작업종류> --params '{"key": "value"}' --target-date 2026-12-21
    uv run python -m finminer_collector backfill ls.investor_flow --from 2004-01-02 --to 2026-12-21
"""

import argparse
import json
import logging
import signal
from datetime import date

from .config import get_settings
from .db import create_pool
from .jobqueue import Job, JobQueue, Worker, connect_redis
from .jobs import HANDLERS
from .log import setup_logging

log = logging.getLogger("finminer_collector")

# 종목별로 쪼개 넣을 수 있는 백필 작업 → 대상 목록 params 이름
BACKFILL_TARGETS = {"ls.investor_flow": "stock_codes"}


def _backfill(args, settings, queue: JobQueue) -> None:
    """그날(--to) 상장 중인 종목마다 작업 하나씩 넣는다. 종목 하나가 실패해도 다른 종목에 영향이 없다."""
    target_param = BACKFILL_TARGETS.get(args.type)
    if target_param is None:
        raise SystemExit(f"종목별 백필을 지원하지 않는 작업: {args.type} (지원: {', '.join(BACKFILL_TARGETS)})")
    start, end = date.fromisoformat(args.from_date), date.fromisoformat(args.to_date)
    if start > end:
        raise SystemExit("--from이 --to보다 늦습니다")

    pool = create_pool(settings.postgres_conninfo(), max_size=1)
    try:
        with pool.connection() as conn:
            codes = [c for (c,) in conn.execute(
                """SELECT stock_code FROM stock
                   WHERE (listed_date IS NULL OR listed_date <= %(d)s) AND (delisted_date IS NULL OR delisted_date > %(d)s)
                   ORDER BY stock_code""", {"d": end}).fetchall()]
    finally:
        pool.close()
    if args.limit:
        codes = codes[: args.limit]
    if not codes:
        raise SystemExit("대상 종목이 없습니다. ls.stock_master를 먼저 돌리세요")
    if len(codes) > settings.job_stream_maxlen // 2:
        raise SystemExit(f"한 번에 {len(codes)}개는 스트림 보관 한도({settings.job_stream_maxlen})에 비해 많습니다. --limit로 나누세요")

    for code in codes:
        queue.enqueue(Job(type=args.type, params={target_param: [code], "from": start.isoformat(), "to": end.isoformat()}))
    log.info("백필 작업 %d개 넣음: %s %s~%s", len(codes), args.type, start, end,
             extra={"event": "backfill_enqueued", "count": len(codes)})
    print(f"{len(codes)}개 작업을 넣었습니다 ({args.type} {start}~{end})")


def main() -> None:
    try:
        _main()
    except SystemExit:
        raise
    except Exception:
        # 처리되지 않은 오류로 끝날 때도 JSON 로그 한 줄로 남긴다 (#87). Docker가 다시 띄운다
        log.exception("수집기 비정상 종료", extra={"event": "fatal"})
        raise SystemExit(1) from None


def _main() -> None:
    parser = argparse.ArgumentParser(prog="finminer_collector")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("worker", help="작업 큐 워커 실행")
    enq = sub.add_parser("enqueue", help="작업 넣기")
    enq.add_argument("type")
    enq.add_argument("--params", default="{}")
    enq.add_argument("--target-date")
    bf = sub.add_parser("backfill", help="종목마다 백필 작업 넣기")
    bf.add_argument("type")
    bf.add_argument("--from", dest="from_date", required=True)
    bf.add_argument("--to", dest="to_date", required=True)
    bf.add_argument("--limit", type=int, help="앞에서부터 이 개수만 (시험용)")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.secret_values(), level=settings.log_level, fmt=settings.log_format)
    client = connect_redis(settings)
    queue = JobQueue(client, settings)

    if args.command == "enqueue":
        if args.type not in HANDLERS:
            raise SystemExit(f"등록되지 않은 작업 종류: {args.type} (등록: {', '.join(sorted(HANDLERS))})")
        job = Job(type=args.type, params=json.loads(args.params), target_date=args.target_date)
        message_id = queue.enqueue(job)
        log.info("작업 넣음 %s (target_date=%s)", job.type, job.target_date, extra={"event": "enqueued"})
        print(message_id)
        return
    if args.command == "backfill":
        _backfill(args, settings, queue)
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
