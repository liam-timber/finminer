"""
LS증권 Open API — t3341 재무순위종합

POST /stock/investinfo
문서: [주식] 투자정보 > 재무순위종합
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

from db.repository import record_collect_run, save_financial_ranks
from ls.client import LSApiError
from ls.config import base_url
from ls.investinfo import fetch_t3341
from ls.log import setup_logging

MARKET_GUBUN = {"0": "ALL", "1": "KOSPI", "2": "KOSDAQ"}
RANK_GUBUN1 = {
    "1": "매출액증가율",
    "2": "영업이익증가율",
    "3": "세전계속이익증가율",
    "4": "부채비율",
    "5": "유보율",
    "6": "EPS",
    "7": "BPS",
    "8": "ROE",
    "9": "PER",
    "a": "PBR",
    "b": "PEG",
}
logger = logging.getLogger("finminer.t3341")


def default_output_path(gubun: str, gubun1: str) -> Path:
    market = MARKET_GUBUN[gubun].lower()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path("data") / f"t3341_{market}_{gubun1}_{stamp}.json"


def write_run_summary(
    log_dir: Path,
    *,
    gubun: str,
    gubun1: str,
    row_count: int,
    output: Path | None,
    elapsed_sec: float,
    success: bool,
    error: str | None = None,
) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    summary_path = log_dir / f"run_t3341_{datetime.now():%Y%m%d_%H%M%S}.json"
    payload = {
        "tr_cd": "t3341",
        "gubun": gubun,
        "market": MARKET_GUBUN[gubun],
        "gubun1": gubun1,
        "rank_by": RANK_GUBUN1.get(gubun1, gubun1),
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

    parser = argparse.ArgumentParser(description="LS증권 t3341 재무순위종합 조회")
    parser.add_argument(
        "--gubun",
        choices=tuple(MARKET_GUBUN.keys()),
        default="1",
        help="0=전체, 1=코스피, 2=코스닥 (기본: 1)",
    )
    parser.add_argument(
        "--gubun1",
        choices=tuple(RANK_GUBUN1.keys()),
        default="8",
        help="순위 기준 (기본: 8=ROE)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="JSON 저장 경로",
    )
    parser.add_argument("--no-save", action="store_true", help="JSON 저장 안 함")
    parser.add_argument("--no-db", action="store_true", help="SQLite 저장 안 함")
    parser.add_argument("--log-dir", type=Path, default=Path("logs"))
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="수집 페이지 상한 (0=전체, 디버그용)",
    )
    parser.add_argument("--limit", type=int, default=5, help="콘솔 미리보기 건수")
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    setup_logging(name="finminer", log_dir=args.log_dir, level=level)

    output_path = None if args.no_save else (
        args.output or default_output_path(args.gubun, args.gubun1)
    )

    logger.info("=== t3341 run start ===")
    logger.info(
        "market=%s rank_by=%s (%s)",
        MARKET_GUBUN[args.gubun],
        args.gubun1,
        RANK_GUBUN1[args.gubun1],
    )

    started = time.perf_counter()
    rows: list[dict] = []
    error_msg: str | None = None

    try:
        rows = fetch_t3341(
            args.gubun,
            args.gubun1,
            max_pages=args.max_pages,
        )
    except LSApiError as exc:
        error_msg = str(exc)
        logger.exception("API error")
    except Exception as exc:
        error_msg = str(exc)
        logger.exception("unexpected error")
    finally:
        elapsed = time.perf_counter() - started

    success = error_msg is None
    market_label = MARKET_GUBUN[args.gubun]

    if success:
        logger.info("received %d rows in %.2fs", len(rows), elapsed)
        if not args.no_db:
            db_count = save_financial_ranks(
                market_gubun=args.gubun,
                rank_gubun1=args.gubun1,
                rows=rows,
            )
            run_id = record_collect_run(
                tr_cd="t3341",
                gubun=args.gubun,
                market=market_label,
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
            logger.info("saved json: %s", output_path.resolve())
        if args.limit > 0 and rows:
            preview = json.dumps(rows[: args.limit], ensure_ascii=False, indent=2)
            logger.info("preview (first %d):\n%s", min(args.limit, len(rows)), preview)
    else:
        logger.error("run failed: %s", error_msg)
        if not args.no_db:
            record_collect_run(
                tr_cd="t3341",
                gubun=args.gubun,
                market=market_label,
                row_count=0,
                elapsed_sec=elapsed,
                success=False,
                error=error_msg,
            )

    summary_path = write_run_summary(
        args.log_dir,
        gubun=args.gubun,
        gubun1=args.gubun1,
        row_count=len(rows),
        output=output_path,
        elapsed_sec=elapsed,
        success=success,
        error=error_msg,
    )
    logger.info("run summary: %s", summary_path.resolve())
    logger.info("=== t3341 run end (success=%s) ===", success)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
