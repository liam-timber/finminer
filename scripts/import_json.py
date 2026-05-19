"""
기존 t9945 JSON 파일을 SQLite에 적재합니다.

  uv run python scripts/import_json.py data/t9945_kospi_20260519_111523.json --market KOSPI
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

from db.repository import record_collect_run, save_stock_master

MARKET_FROM_NAME = {"kospi": "KOSPI", "kosdaq": "KOSDAQ"}


def infer_market(path: Path) -> str | None:
    name = path.name.lower()
    for key, market in MARKET_FROM_NAME.items():
        if key in name:
            return market
    return None


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="t9945 JSON → SQLite")
    parser.add_argument("json_path", type=Path, help="적재할 JSON 파일")
    parser.add_argument(
        "--market",
        choices=("KOSPI", "KOSDAQ"),
        help="시장 (미지정 시 파일명에서 추론)",
    )
    args = parser.parse_args()

    if not args.json_path.exists():
        print(f"file not found: {args.json_path}", file=sys.stderr)
        return 1

    market = args.market or infer_market(args.json_path)
    if not market:
        print("market을 --market 으로 지정해 주세요.", file=sys.stderr)
        return 1

    rows = json.loads(args.json_path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        print("JSON root must be an array", file=sys.stderr)
        return 1

    gubun = "1" if market == "KOSPI" else "2"
    count = save_stock_master(market, rows)
    run_id = record_collect_run(
        gubun=gubun,
        market=market,
        row_count=count,
        elapsed_sec=0.0,
        success=True,
        json_path=str(args.json_path),
    )
    print(f"imported {count} stocks ({market}), collect_run id={run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
