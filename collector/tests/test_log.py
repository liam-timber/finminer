"""JSON 로그: 필드, 작업 문맥, 비밀 값 마스킹."""

import io
import json
import logging

import pytest

from finminer_collector.log import add_log_context, log_context, setup_logging


@pytest.fixture()
def json_logs():
    setup_logging(["super-secret-app-key"], fmt="json")
    buffer = io.StringIO()
    logging.getLogger().handlers[0].setStream(buffer)
    yield lambda: [json.loads(line) for line in buffer.getvalue().strip().splitlines()]
    setup_logging()


def test_json_line_has_fields_context_and_extra(json_logs):
    log = logging.getLogger("t")
    with log_context(job_type="ls.investor_flow", job_id="abc", attempt=1):
        add_log_context(run_id=7)
        log.info("작업 완료", extra={"event": "job_done", "duration_ms": 12, "status": "SUCCESS"})
    log.info("문맥 밖")
    first, second = json_logs()
    assert first["msg"] == "작업 완료" and first["level"] == "INFO" and first["ts"].endswith("+09:00")
    assert (first["job_type"], first["run_id"], first["event"], first["duration_ms"]) == ("ls.investor_flow", 7, "job_done", 12)
    assert "job_type" not in second and "run_id" not in second


def test_secrets_are_masked_in_json(json_logs):
    log = logging.getLogger("t")
    log.warning("요청 실패 appkey=super-secret-app-key authorization: Bearer tok-abc123")
    try:
        raise RuntimeError("password=hunter2")
    except RuntimeError:
        log.exception("예외")
    warning, error = json_logs()
    assert "super-secret-app-key" not in warning["msg"] and "tok-abc123" not in warning["msg"]
    assert "hunter2" not in error["exc"]


def test_unknown_format_is_rejected():
    with pytest.raises(ValueError):
        setup_logging(fmt="xml")
