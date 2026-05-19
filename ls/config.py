import os
from functools import lru_cache


def _is_mock() -> bool:
    return os.getenv("LS_USE_MOCK", "false").lower() in ("1", "true", "yes")


@lru_cache
def base_url() -> str:
    if custom := os.getenv("LS_BASE_URL"):
        return custom.rstrip("/")
    return (
        "https://openapi.ls-sec.co.kr:29443"
        if _is_mock()
        else "https://openapi.ls-sec.co.kr:8080"
    )


def app_key() -> str:
    key = os.getenv("LS_APP_KEY") or os.getenv("LS_APPKEY")
    if not key:
        raise ValueError("LS_APP_KEY 환경 변수가 필요합니다.")
    return key


def app_secret() -> str:
    secret = os.getenv("LS_APP_SECRET") or os.getenv("LS_APPSECRET")
    if not secret:
        raise ValueError("LS_APP_SECRET 환경 변수가 필요합니다.")
    return secret
