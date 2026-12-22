"""로깅. 키·토큰·비밀번호가 로그에 남지 않게 마스킹한다 (#39).

- 형식: text(로컬에서 읽기 좋게) 또는 json(서버. 한 줄에 JSON 하나). 컨테이너는 json으로 stdout에 쓰고
  Docker가 회전 보관한다. 나중에 Loki·Grafana가 이 JSON 필드로 검색·집계한다 (docs/deploy.md).
- 작업 문맥: 워커가 작업을 처리하는 동안의 로그에는 job_type, job_id, run_id, attempt가 자동으로 붙는다.
- 집계용 필드: log.info(..., extra={"event": "job_done", "duration_ms": ...})처럼 EXTRA_FIELDS에 있는 키는
  JSON 필드로 따로 나간다.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

MASK = "***"
KST = ZoneInfo("Asia/Seoul")

# 값을 모를 때도 흔한 형태는 가린다: Authorization 헤더, appkey/secret/token 쿼리·JSON 값
_PATTERNS = [
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)[^\s,'\"]+"),
    re.compile(r"(?i)((?:app_?key|app_?secret|secret|token|access_token|password|crtfc_key|servicekey)"
               r"[\"']?\s*[:=]\s*[\"']?)[^\s&,'\"]+"),
]

# JSON 로그에 따로 내보내는 extra 키 (집계·검색용). 비밀 값을 넣지 않는다
EXTRA_FIELDS = (
    "event", "status", "duration_ms", "total_count", "success_count",
    "tr_cd", "stock_code", "error_code", "delay_sec", "retry_attempt", "count",
    "kind", "first_date", "last_date", "max_diff",
)

_job_context: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar("job_context", default={})


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """이 블록 안의 모든 로그에 fields를 붙인다 (중첩하면 합쳐짐)."""
    token = _job_context.set({**_job_context.get(), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _job_context.reset(token)


def add_log_context(**fields: Any) -> None:
    """지금 문맥에 필드를 더한다 (예: run_id는 작업 시작 뒤에 정해짐)."""
    _job_context.set({**_job_context.get(), **{k: v for k, v in fields.items() if v is not None}})


class SecretMaskingFilter(logging.Filter):
    def __init__(self, secrets: list[str] | None = None) -> None:
        super().__init__()
        self._secrets = [s for s in (secrets or []) if len(s) >= 4]

    def mask(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, MASK)
        for pattern in _PATTERNS:
            text = pattern.sub(lambda m: m.group(1) + MASK, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        masked = self.mask(message)
        if masked != message:
            record.msg, record.args = masked, None
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = self.mask(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


class JsonFormatter(logging.Formatter):
    """한 줄에 JSON 하나. 시각은 KST ISO 8601 (밀리초)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, KST).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        payload.update(_job_context.get())
        for key in EXTRA_FIELDS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info and record.exc_info[1] is not None:
            payload["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:
            payload["exc"] = record.exc_text
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        context = _job_context.get()
        if context:
            line += " [" + " ".join(f"{k}={v}" for k, v in context.items()) + "]"
        return line

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:  # noqa: N802
        return datetime.fromtimestamp(record.created, KST).isoformat(sep=" ", timespec="seconds")


def setup_logging(secrets: list[str] | None = None, level: int | str = logging.INFO, fmt: str = "text") -> None:
    if fmt not in ("text", "json"):
        raise ValueError(f"LOG_FORMAT은 text 또는 json: {fmt}")
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handler.addFilter(SecretMaskingFilter(secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level if isinstance(level, int) else level.upper())
    # httpx는 요청마다 INFO를 남긴다 (URL에 비밀 값은 없지만 양이 많음)
    logging.getLogger("httpx").setLevel(logging.WARNING)
