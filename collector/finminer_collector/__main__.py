"""실행: collector/에서 (서버에서는 컨테이너 안에서 같은 명령, scripts/enqueue.sh 참고)

    uv run python -m finminer_collector worker
    uv run python -m finminer_collector enqueue <작업종류> --params '{"key": "value"}' --target-date 2026-12-21
    uv run python -m finminer_collector backfill ls.investor_flow ls.daily_price --to 2026-12-21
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

# 종목별로 쪼개 넣을 수 있는 백필 작업 → (대상 목록 params 이름, 기본 시작일 = 출처에 데이터가 있는 첫날)
BACKFILL_TARGETS: dict[str, tuple[str, str]] = {
    "ls.investor_flow": ("stock_codes", "2004-01-02"),   # t1717: 그 전은 전부 0 (실측)
    "ls.daily_price": ("stock_codes", "1985-01-04"),     # t8410: 일봉 시작일 (실측). 이 날부터면 상장일도 채움
    "ls.price_adjustment": ("stock_codes", "1985-01-04"),  # t1305 기준가 → 수정 계수 (#20). 일봉 백필 뒤에
    "dart.disclosure": ("corp_codes", "2001-01-01"),     # DART 공시 목록 (#16). 회사마다 (종목이 아니라)
    "dart.financial": ("corp_codes", "2015-01-01"),      # DART 재무제표 (#17). 2015 사업연도부터, 공시 목록(#16) 먼저
}


def _backfill(args, settings, queue: JobQueue) -> None:
    """그날(--to) 상장 중인 종목마다 작업을 백필 큐(job:backfill)에 넣는다. 매일 수집보다 뒤에 처리된다 (#123). 작업 종류를 여러 개 주면 종목마다 번갈아 넣어서
    워커 여러 개가 서로 다른 TR(호출 한도 버킷이 따로)을 동시에 쓰게 한다."""
    unknown = [t for t in args.types if t not in BACKFILL_TARGETS]
    if unknown:
        raise SystemExit(f"종목별 백필을 지원하지 않는 작업: {', '.join(unknown)} (지원: {', '.join(BACKFILL_TARGETS)})")
    end = date.fromisoformat(args.to_date)
    starts = {t: date.fromisoformat(args.from_date or BACKFILL_TARGETS[t][1]) for t in args.types}
    for t, start in starts.items():
        if start > end:
            raise SystemExit(f"{t}: 시작일 {start}이 --to {end}보다 늦습니다")

    kinds = {BACKFILL_TARGETS[t][0] for t in args.types}
    if len(kinds) > 1:
        raise SystemExit("종목별 작업과 회사별 작업(dart.*)은 따로 넣으세요")
    kind = kinds.pop()
    if getattr(args, "missing", False) and args.types != ["dart.disclosure"]:
        raise SystemExit("--missing은 dart.disclosure만 지원합니다 (공시가 없는 회사)")
    pool = create_pool(settings.postgres_conninfo(), max_size=1)
    try:
        with pool.connection() as conn:
            if kind == "corp_codes" and getattr(args, "missing", False):
                # 아직 공시가 하나도 없는 회사만 (#135: 중간에 멈춘 백필을 이미 받은 회사 없이 다시 넣기)
                codes = [c for (c,) in conn.execute(
                    """SELECT c.corp_code FROM company c
                       WHERE NOT EXISTS (SELECT 1 FROM disclosure d WHERE d.company_id = c.id)
                       ORDER BY c.corp_code""").fetchall()]
            elif kind == "corp_codes":
                codes = [c for (c,) in conn.execute("SELECT corp_code FROM company ORDER BY corp_code").fetchall()]
            else:
                codes = [c for (c,) in conn.execute(
                    """SELECT stock_code FROM stock
                       WHERE (listed_date IS NULL OR listed_date <= %(d)s) AND (delisted_date IS NULL OR delisted_date > %(d)s)
                       ORDER BY stock_code""", {"d": end}).fetchall()]
    finally:
        pool.close()
    if args.limit:
        codes = codes[: args.limit]
    if not codes:
        raise SystemExit("대상이 없습니다. ls.stock_master(종목) 또는 dart.company(회사)를 먼저 돌리세요")
    total = len(codes) * len(args.types)
    if total > settings.job_stream_maxlen // 2:
        raise SystemExit(f"한 번에 {total}개는 스트림 보관 한도({settings.job_stream_maxlen})에 비해 많습니다. --limit로 나누세요")

    for code in codes:
        for t in args.types:
            target_param = BACKFILL_TARGETS[t][0]
            queue.enqueue(Job(type=t, params={target_param: [code], "from": starts[t].isoformat(), "to": end.isoformat()}))
    ranges = ", ".join(f"{t} {starts[t]}~{end}" for t in args.types)
    log.info("백필 작업 %d개 넣음: %s", total, ranges, extra={"event": "backfill_enqueued", "count": total})
    print(f"{total}개 작업을 넣었습니다 ({'회사' if kind == 'corp_codes' else '종목'} {len(codes)}개 × {len(args.types)}종: {ranges})")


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
    bf = sub.add_parser("backfill", help="종목마다 백필 작업 넣기 (여러 종류면 번갈아)")
    bf.add_argument("types", nargs="+", metavar="type")
    bf.add_argument("--from", dest="from_date", help="모든 종류에 같은 시작일 (없으면 종류별 기본값)")
    bf.add_argument("--to", dest="to_date", required=True)
    bf.add_argument("--limit", type=int, help="앞에서부터 이 개수만 (시험용)")
    bf.add_argument("--missing", action="store_true", help="dart.disclosure: 아직 공시가 없는 회사만 (#135)")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.secret_values(), level=settings.log_level, fmt=settings.log_format,
                  log_dir=settings.log_dir, job_types=HANDLERS.keys())
    client = connect_redis(settings)
    queue = JobQueue(client, settings)                                         # 우선 (매일·예약)
    backfill_queue = JobQueue(client, settings, settings.job_backfill_stream)  # 백필 (#123)

    if args.command == "enqueue":
        if args.type not in HANDLERS:
            raise SystemExit(f"등록되지 않은 작업 종류: {args.type} (등록: {', '.join(sorted(HANDLERS))})")
        job = Job(type=args.type, params=json.loads(args.params), target_date=args.target_date)
        message_id = queue.enqueue(job)
        log.info("작업 넣음 %s (target_date=%s)", job.type, job.target_date, extra={"event": "enqueued"})
        print(message_id)
        return
    if args.command == "backfill":
        _backfill(args, settings, backfill_queue)
        return

    pool = create_pool(settings.postgres_conninfo())
    worker = Worker(queue, pool, HANDLERS, backfill_queue=backfill_queue)
    signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    try:
        worker.run_forever()
    finally:
        pool.close()


if __name__ == "__main__":
    main()
