"""
LS증권 Open API — t9945 주식마스터 조회

gubun: 1=코스피(KSP), 2=코스닥(KSD)
문서: https://openapi.ls-sec.co.kr/apiservice?group_id=73142d9f-1983-48d2-8543-89b75535d34c&api_id=54a99b02-dbba-4057-8756-9ac759c9a2ed
"""

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from ls.client import LSApiError, call_tr, call_tr_all_pages

OUT_BLOCK = "t9945OutBlock"
MARKET_LABEL = {"1": "KOSPI", "2": "KOSDAQ"}


def fetch_stock_master(gubun: str, *, paginate: bool = True) -> list[dict]:
    body = {"t9945InBlock": {"gubun": gubun}}

    if paginate:
        return call_tr_all_pages("t9945", body, OUT_BLOCK)

    data = call_tr("t9945", body)
    chunk = data.get(OUT_BLOCK) or []
    return chunk if isinstance(chunk, list) else []


def main() -> None:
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
        help="JSON 저장 경로 (예: data/kospi_master.json)",
    )
    parser.add_argument("--limit", type=int, default=10, help="콘솔 미리보기 건수")
    args = parser.parse_args()

    market = MARKET_LABEL[args.gubun]
    print(f"t9945 조회 중… ({market})")

    try:
        rows = fetch_stock_master(args.gubun, paginate=not args.no_paginate)
    except LSApiError as exc:
        print(f"API 오류: {exc}")
        raise SystemExit(1) from exc

    print(f"수신: {len(rows)}건")

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(rows, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"저장: {args.output}")

    preview = rows[: args.limit]
    if preview:
        print(json.dumps(preview, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
