import logging
import os
import time
from typing import Any

import requests

from .auth import get_access_token
from .config import base_url

logger = logging.getLogger("finminer.ls.client")


class LSApiError(RuntimeError):
    pass


def call_tr(
    tr_cd: str,
    body: dict[str, Any],
    *,
    path: str = "/stock/market-data",
    tr_cont: str = "N",
    tr_cont_key: str = "",
) -> dict[str, Any]:
    """LS Open API TR 호출 (단일 요청)."""
    token = get_access_token()
    url = f"{base_url()}{path}"
    headers = {
        "content-type": "application/json; charset=utf-8",
        "authorization": f"Bearer {token}",
        "tr_cd": tr_cd,
        "tr_cont": tr_cont,
        "tr_cont_key": tr_cont_key,
        "mac_address": os.getenv("LS_MAC_ADDRESS", ""),
    }

    logger.debug(
        "POST %s tr_cd=%s tr_cont=%s",
        path,
        tr_cd,
        tr_cont,
    )
    response = requests.post(url, headers=headers, json=body, timeout=60)
    response.raise_for_status()
    data = response.json()

    rsp_cd = data.get("rsp_cd")
    if rsp_cd and rsp_cd != "00000":
        logger.error("API rsp_cd=%s msg=%s", rsp_cd, data.get("rsp_msg"))
        raise LSApiError(f"{rsp_cd}: {data.get('rsp_msg', data)}")

    return data


def call_tr_all_pages(
    tr_cd: str,
    body: dict[str, Any],
    out_block: str,
    *,
    path: str = "/stock/market-data",
    pause_seconds: float = 0.55,
) -> list[dict[str, Any]]:
    """연속 조회(tr_cont)가 있을 때 out_block 배열을 모두 수집합니다."""
    rows: list[dict[str, Any]] = []
    tr_cont = "N"
    tr_cont_key = ""
    page = 0

    while True:
        page += 1
        data = call_tr(
            tr_cd,
            body,
            path=path,
            tr_cont=tr_cont,
            tr_cont_key=tr_cont_key,
        )
        chunk = data.get(out_block) or []
        if isinstance(chunk, list):
            rows.extend(chunk)
            logger.info(
                "page %d: +%d rows (total %d)",
                page,
                len(chunk),
                len(rows),
            )

        header = data.get("header") or {}
        next_cont = header.get("tr_cont") or data.get("tr_cont")
        if next_cont != "Y":
            break

        tr_cont = "Y"
        tr_cont_key = header.get("tr_cont_key") or data.get("tr_cont_key") or ""
        if not tr_cont_key:
            logger.warning("tr_cont=Y but tr_cont_key missing; stop pagination")
            break

        logger.debug("next page (tr_cont_key=%s)", tr_cont_key)
        time.sleep(pause_seconds)

    return rows
