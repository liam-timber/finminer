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


# ── 작업 종류별·날짜별 파일 (#92) ─────────────────────────

from datetime import datetime  # noqa: E402

from finminer_collector.log import KST  # noqa: E402


def test_file_logs_go_to_job_type_folder_by_kst_date(tmp_path):
    setup_logging(["super-secret-app-key"], fmt="text", log_dir=str(tmp_path),
                  job_types=["ls.daily_price", "ls.investor_flow"])
    log = logging.getLogger("t")
    try:
        log.info("워커 시작")
        with log_context(job_type="ls.daily_price", job_id="a1"):
            log.info("일봉 작업", extra={"event": "job_done"})
        with log_context(job_type="ls.investor_flow", job_id="b2"):
            log.warning("키 노출 시도 appkey=super-secret-app-key")
        with log_context(job_type="../../etc/evil", job_id="c3"):  # 등록되지 않은 종류는 경로로 쓰지 않음
            log.info("이상한 작업")
    finally:
        setup_logging()
    today = datetime.now(KST).date().isoformat()
    folders = sorted(p.name for p in tmp_path.iterdir())
    assert folders == ["ls.daily_price", "ls.investor_flow", "worker"]
    daily = [json.loads(line) for line in (tmp_path / "ls.daily_price" / f"{today}.log").read_text().splitlines()]
    assert len(daily) == 1 and daily[0]["event"] == "job_done" and daily[0]["job_id"] == "a1"
    flow = (tmp_path / "ls.investor_flow" / f"{today}.log").read_text()
    assert "super-secret-app-key" not in flow and "***" in flow          # 파일에도 마스킹
    worker = [json.loads(line)["msg"] for line in (tmp_path / "worker" / f"{today}.log").read_text().splitlines()]
    assert worker == ["워커 시작", "이상한 작업"]


def test_two_processes_append_whole_lines(tmp_path):
    """워커 2개가 같은 파일에 동시에 써도 줄이 섞이지 않는다."""
    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_write_many, args=(str(tmp_path), n)) for n in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
    today = datetime.now(KST).date().isoformat()
    lines = (tmp_path / "ls.daily_price" / f"{today}.log").read_text().splitlines()
    assert len(lines) == 2 * 300
    assert all(json.loads(line)["msg"].startswith("p") for line in lines)


def _write_many(base: str, n: int) -> None:
    setup_logging(fmt="text", log_dir=base, job_types=["ls.daily_price"])
    with log_context(job_type="ls.daily_price"):
        for i in range(300):
            logging.getLogger("t").info("p%d-%d %s", n, i, "x" * 200)
