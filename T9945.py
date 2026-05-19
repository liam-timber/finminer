"""
LS증권 Open API — t9945 주식마스터 조회 + 실행 로그

gubun: 1=코스피(KSP), 2=코스닥(KSD)
문서: https://openapi.ls-sec.co.kr/apiservice?group_id=73142d9f-1983-48d2-8543-89b75535d34c&api_id=54a99b02-dbba-4057-8756-9ac759c9a2ed
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from db.repository import record_collect_run, save_stock_master
from ls.client import LSApiError, call_tr, call_tr_all_pages
from ls.config import base_url
from ls.log import setup_logging

OUT_BLOCK = "t9945OutBlock"
MARKET_LABEL = {"1": "KOSPI", "2": "KOSDAQ"}
logger = logging.getLogger("finminer.t9945")


def fetch_stock_master(gubun: str, *, paginate: bool = True) -> list[dict]:
    body = {"t9945InBlock": {"gubun": gubun}}
    logger.info("fetch t9945 gubun=%s paginate=%s", gubun, paginate)

    if paginate:
        return call_tr_all_pages("t9945", body, OUT_BLOCK)

    data = call_tr("t9945", body)
    chunk = data.get(OUT_BLOCK) or []
    rows = chunk if isinstance(chunk, list) else []
    logger.info("single request: %d rows", len(rows))
    return rows


def default_output_path(gubun: str) -> Path:
    market = MARKET_LABEL[gubun].lower()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path("data") / f"t9945_{market}_{stamp}.json"


def write_run_summary(
    log_dir: Path,
    *,
    gubun: str,
    row_count: int,
    output: Path | None,
    elapsed_sec: float,
    success: bool,
    error: str | None = None,
) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    summary_path = log_dir / f"run_{datetime.now():%Y%m%d_%H%M%S}.json"
    payload = {
        "tr_cd": "t9945",
        "gubun": gubun,
        "market": MARKET_LABEL[gubun],
        "row_count": row_count,
        "output": str(output) if output else None,
        "elapsed_sec": round(elapsed_sec, 2),
        "success": success,
        "error": error,
        "base_url": base_url(),
        "finished_at": datetime.now().isoformat(timespec="seconds"),
    }
    summary_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary_path


def main() -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(description="LS증권 t9945 주식마스터 조회")
    parser.add_argument(
        "--gubun",
        choices=("1", "2"),
        default="1",
        help="1=코스피, 2=코스닥 (기본: 1)",
    )
    parser.add_argument(
        "--no-paginate",
        action="store_true",
        help="연속 조회 없이 1회만 요청",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="JSON 저장 경로 (미지정 시 data/t9945_{시장}_{시각}.json)",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="JSON 파일 저장 안 함",
    )
    parser.add_argument(
        "--no-db",
        action="store_true",
        help="SQLite 저장 안 함",
    )
    parser.add_argument(
        "--log-dir",
        type=Path,
        default=Path("logs"),
        help="로그·실행 요약 저장 폴더 (기본: logs)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="DEBUG 로그 출력",
    )
    parser.add_argument("--limit", type=int, default=5, help="콘솔 미리보기 건수")
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    setup_logging(name="finminer", log_dir=args.log_dir, level=level)

    market = MARKET_LABEL[args.gubun]
    output_path = None if args.no_save else (args.output or default_output_path(args.gubun))

    logger.info("=== t9945 run start ===")
    logger.info("market=%s base_url=%s", market, base_url())
    started = time.perf_counter()
    rows: list[dict] = []
    error_msg: str | None = None

    try:
        rows = fetch_stock_master(args.gubun, paginate=not args.no_paginate)
    except LSApiError as exc:
        error_msg = str(exc)
        logger.exception("API error")
    except Exception as exc:
        error_msg = str(exc)
        logger.exception("unexpected error")
    finally:
        elapsed = time.perf_counter() - started

    success = error_msg is None
    if success:
        logger.info("received %d rows in %.2fs", len(rows), elapsed)
        if not args.no_db:
            db_count = save_stock_master(market, rows)
            run_id = record_collect_run(
                gubun=args.gubun,
                market=market,
                row_count=db_count,
                elapsed_sec=elapsed,
                success=True,
                json_path=str(output_path) if output_path else None,
            )
            logger.info("saved to sqlite: %d rows (collect_run id=%s)", db_count, run_id)
        if output_path:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(rows, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            logger.info("saved data: %s", output_path.resolve())
        if args.limit > 0 and rows:
            preview = json.dumps(rows[: args.limit], ensure_ascii=False, indent=2)
            logger.info("preview (first %d):\n%s", min(args.limit, len(rows)), preview)
    else:
        logger.error("run failed: %s", error_msg)
        if not args.no_db:
            record_collect_run(
                gubun=args.gubun,
                market=market,
                row_count=len(rows),
                elapsed_sec=elapsed,
                success=False,
                error=error_msg,
            )

    summary_path = write_run_summary(
        args.log_dir,
        gubun=args.gubun,
        row_count=len(rows),
        output=output_path,
        elapsed_sec=elapsed,
        success=success,
        error=error_msg,
    )
    logger.info("run summary: %s", summary_path.resolve())
    logger.info("=== t9945 run end (success=%s) ===", success)

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
