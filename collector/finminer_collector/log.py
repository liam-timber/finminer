"""로깅. 키·토큰·비밀번호가 로그에 남지 않게 마스킹한다 (#39).

- 형식: text(로컬에서 읽기 좋게) 또는 json(서버. 한 줄에 JSON 하나). 컨테이너는 json으로 stdout에 쓰고
  Docker가 회전 보관한다. 나중에 Loki·Grafana가 이 JSON 필드로 검색·집계한다 (docs/deploy.md).
- 작업 문맥: 워커가 작업을 처리하는 동안의 로그에는 job_type, job_id, run_id, attempt가 자동으로 붙는다.
- 집계용 필드: log.info(..., extra={"event": "job_done", "duration_ms": ...})처럼 EXTRA_FIELDS에 있는 키는
  JSON 필드로 따로 나간다.
- 파일 보관 (#92): log_dir을 주면 stdout과 함께 <log_dir>/<작업 종류>/<YYYY-MM-DD>.log에도 JSON 한 줄씩 쓴다.
  작업 밖 로그(워커 시작, Redis 오류 등)와 등록되지 않은 작업 종류는 <log_dir>/worker/. 날짜는 KST.
  재배포로 컨테이너가 바뀌어도 남는다. 보관 기간이 지난 파일은 cron이 지운다 (deploy/crontab.example).
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
from collections.abc import Collection, Iterator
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
    "base_events", "rate_events", "mismatch_count", "ignored_count", "rejected_count", "break_count",
    "listing_count",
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


WORKER_LOG_FOLDER = "worker"


class JobFileHandler(logging.Handler):
    """<base>/<작업 종류>/<KST 날짜>.log에 한 줄씩 덧붙인다.

    - 레코드마다 파일을 append로 열고 닫는다. 워커 여러 개(프로세스)가 같은 파일에 써도 한 줄이 한 번의
      write라 줄이 섞이지 않고, 날짜가 바뀌면 자연히 새 파일이 된다 (회전 경합 없음). 수집 로그 양에는 충분히 빠르다.
    - 폴더 이름은 등록된 작업 종류만 쓴다. 큐 메시지의 type은 밖에서 들어올 수 있어(관리 API 등)
      그대로 경로에 쓰면 폴더가 마구 생기거나 경로를 벗어날 수 있다.
    """

    def __init__(self, base_dir: str, job_types: Collection[str]) -> None:
        super().__init__()
        self.base_dir = base_dir
        self.job_types = frozenset(job_types)
        self._made: set[str] = set()

    def folder_for(self, job_type: str | None) -> str:
        return job_type if job_type in self.job_types else WORKER_LOG_FOLDER

    def emit(self, record: logging.LogRecord) -> None:
        try:
            folder = self.folder_for(_job_context.get().get("job_type"))
            day = datetime.fromtimestamp(record.created, KST).date().isoformat()
            directory = os.path.join(self.base_dir, folder)
            if directory not in self._made:
                os.makedirs(directory, exist_ok=True)
                self._made.add(directory)
            line = self.format(record).replace("\n", " ") + "\n"
            with open(os.path.join(directory, f"{day}.log"), "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:  # noqa: BLE001 - 로그 파일 문제로 수집이 멈추면 안 된다
            self.handleError(record)


def setup_logging(secrets: list[str] | None = None, level: int | str = logging.INFO, fmt: str = "text",
                  *, log_dir: str | None = None, job_types: Collection[str] = ()) -> None:
    if fmt not in ("text", "json"):
        raise ValueError(f"LOG_FORMAT은 text 또는 json: {fmt}")
    masking = SecretMaskingFilter(secrets)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handler.addFilter(masking)
    handlers: list[logging.Handler] = [handler]
    if log_dir:
        file_handler = JobFileHandler(log_dir, job_types)
        file_handler.setFormatter(JsonFormatter())  # 파일은 항상 JSON (검색·Loki용)
        file_handler.addFilter(masking)
        handlers.append(file_handler)
    root = logging.getLogger()
    root.handlers[:] = handlers
    root.setLevel(level if isinstance(level, int) else level.upper())
    # httpx는 요청마다 INFO를 남긴다 (URL에 비밀 값은 없지만 양이 많음)
    logging.getLogger("httpx").setLevel(logging.WARNING)
