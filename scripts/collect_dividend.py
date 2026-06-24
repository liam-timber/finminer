"""financial_data 종목에 t3320(기업개요)의 배당 정보를 채웁니다.

  uv run python scripts/collect_dividend.py            # 전체(financial_data 1,249종목)
  uv run python scripts/collect_dividend.py --limit 5  # 앞 5종목만 (테스트)

t3320은 초당 1건 제한이라 종목당 약 1.05초 간격으로 호출합니다.
"""

import argparse
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from sqlalchemy import select

from db.models import FinancialData
from db.session import SessionLocal, init_db
from ls.investinfo import fetch_t3320

logger = logging.getLogger("finminer.dividend")


def to_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def main() -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    parser = argparse.ArgumentParser(description="t3320 배당 정보 수집 → financial_data")
    parser.add_argument("--limit", type=int, default=0, help="처리 종목 수 상한 (0=전체)")
    parser.add_argument("--pause", type=float, default=1.05, help="호출 간격(초)")
    args = parser.parse_args()

    init_db()
    session = SessionLocal()
    pairs = session.execute(
        select(FinancialData.market, FinancialData.shcode).order_by(FinancialData.shcode)
    ).all()
    if args.limit > 0:
        pairs = pairs[: args.limit]

    total = len(pairs)
    ok = fail = 0
    logger.info("배당 수집 시작: %d종목 (간격 %.2fs)", total, args.pause)

    for i, (market, shcode) in enumerate(pairs, 1):
        try:
            d = fetch_t3320(shcode)
            obj = session.get(FinancialData, (market, shcode))
            if obj is not None:
                obj.dividend = to_float(d.get("cashsis"))
                obj.dividend_yield = to_float(d.get("cashrate"))
                ok += 1
        except Exception as exc:  # noqa: BLE001 - 개별 종목 실패는 건너뜀
            fail += 1
            logger.warning("실패 %s/%s: %s", market, shcode, exc)

        if i % 10 == 0 or i == total:
            session.commit()
            logger.info("진행 %d/%d (성공 %d, 실패 %d)", i, total, ok, fail)

        if i < total:
            time.sleep(args.pause)

    session.commit()
    session.close()
    logger.info("완료: 성공 %d, 실패 %d / %d", ok, fail, total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
