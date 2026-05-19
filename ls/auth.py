import logging
import time

import requests

from .config import app_key, app_secret, base_url

logger = logging.getLogger("finminer.ls.auth")

_token: str | None = None
_expires_at: float = 0.0


def get_access_token(*, force_refresh: bool = False) -> str:
    """App Key/Secret으로 OAuth 접근 토큰을 발급합니다."""
    global _token, _expires_at

    if not force_refresh and _token and time.time() < _expires_at:
        logger.debug("cached access token in use")
        return _token

    logger.info("requesting access token from %s", base_url())
    url = f"{base_url()}/oauth2/token"
    response = requests.post(
        url,
        headers={"content-type": "application/x-www-form-urlencoded"},
        params={
            "grant_type": "client_credentials",
            "appkey": app_key(),
            "appsecretkey": app_secret(),
            "scope": "oob",
        },
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()

    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"access_token 없음: {data}")

    expires_in = int(data.get("expires_in", 3600))
    _token = token
    _expires_at = time.time() + max(expires_in - 60, 60)
    logger.info("access token issued (expires_in=%ss)", expires_in)
    return token
