"""LS증권 [주식] 투자정보 TR (/stock/investinfo)."""

import logging
import time
from typing import Any

from .client import call_tr

logger = logging.getLogger("finminer.ls.investinfo")

INVESTINFO_PATH = "/stock/investinfo"


def fetch_t3341(
    gubun: str,
    gubun1: str,
    *,
    gubun2: str = "1",
    pause_seconds: float = 1.05,
    max_pages: int = 0,
) -> list[dict[str, Any]]:
    """재무순위종합(t3341) 전체 페이지 수집.

    첫 조회: idx=0, tr_cont=N
    연속 조회: OutBlock.idx + tr_cont=Y, tr_cont_key='' (헤더의 key=0은 사용하지 않음)
    """
    rows: list[dict[str, Any]] = []
    idx = 0
    tr_cont = "N"
    page = 0

    while True:
        page += 1
        body = {
            "t3341InBlock": {
                "gubun": gubun,
                "gubun1": gubun1,
                "gubun2": gubun2,
                "idx": idx,
            }
        }
        data = call_tr(
            "t3341",
            body,
            path=INVESTINFO_PATH,
            tr_cont=tr_cont,
            tr_cont_key="",
        )

        chunk = data.get("t3341OutBlock1") or []
        if isinstance(chunk, list) and chunk:
            rows.extend(chunk)

        meta = data.get("t3341OutBlock") or {}
        cnt = int(meta.get("cnt") or 0)
        next_idx = int(meta.get("idx") or 0)

        logger.info(
            "t3341 page %d: +%d rows (total %d) cnt=%d idx=%s->%s tr_cont=%s",
            page,
            len(chunk) if isinstance(chunk, list) else 0,
            len(rows),
            cnt,
            idx,
            next_idx,
            tr_cont,
        )

        if not chunk:
            break
        if len(rows) >= cnt > 0:
            break
        if max_pages > 0 and page >= max_pages:
            break
        if page > 1 and next_idx == idx:
            break

        idx = next_idx
        tr_cont = "Y"
        time.sleep(pause_seconds)

    return rows
