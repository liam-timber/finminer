"""DART 호출 한도 (#135): 하루 예산·020 → 미룸, 연결 시간 초과 재시도, 워커의 미룸 처리, backfill --missing."""

import argparse
import json
from datetime import date, datetime

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import dart_disclosure as dd
from finminer_collector.__main__ import _backfill
from finminer_collector.jobqueue import KST, DeferJob, Job, JobContext, JobQueue, JobResult, Worker, seconds_until_kst
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.dart import DAILY_KEY, DartBudgetExceeded, DartClient


@pytest.fixture()
def dart_settings(settings):
    return settings.model_copy(update={"dart_api_key": SecretStr("test-key"), "dart_daily_budget": 3})


def client_with(redis_client, dart_settings, handler, sleeps=None) -> DartClient:
    http = httpx.Client(base_url="https://opendart.fss.or.kr/api", transport=httpx.MockTransport(handler))
    client = DartClient(redis_client, dart_settings, http=http, sleep=(sleeps.append if sleeps is not None else lambda s: None))
    client._bucket._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    return client


def ok_company(request):
    return httpx.Response(200, json={"status": "000", "acc_mt": "12"})


def test_seconds_until_kst():
    now = datetime(2026, 12, 26, 13, 0, tzinfo=KST)
    assert seconds_until_kst(6, 10, now) == (17 * 60 + 10) * 60          # 다음 날 06:10
    assert seconds_until_kst(14, 0, now) == 3600                         # 오늘 14:00


def test_daily_budget_defers_after_limit(redis_client, dart_settings):
    client = client_with(redis_client, dart_settings, ok_company)
    for _ in range(3):
        assert client.company("00126380")["acc_mt"] == "12"
    with pytest.raises(DartBudgetExceeded) as e:
        client.company("00126380")
    assert isinstance(e.value, DeferJob) and e.value.delay_sec > 0
    key = DAILY_KEY.format(day=datetime.now(KST).strftime("%Y%m%d"))
    assert int(redis_client.get(key)) == 4 and 0 < redis_client.ttl(key) <= 2 * 86400


def test_status_020_defers(redis_client, dart_settings):
    client = client_with(redis_client, dart_settings.model_copy(update={"dart_daily_budget": 100}),
                         lambda r: httpx.Response(200, json={"status": "020", "message": "요청 제한을 초과하였습니다."}))
    with pytest.raises(DartBudgetExceeded, match="020"):
        client.company("00126380")


def test_connect_timeout_is_retried_with_backoff(redis_client, dart_settings):
    calls = []

    def flaky(request):
        calls.append(1)
        if len(calls) <= 2:
            raise httpx.ConnectTimeout("timed out")
        return ok_company(request)

    sleeps = []
    client = client_with(redis_client, dart_settings.model_copy(update={"dart_daily_budget": 100}), flaky, sleeps)
    assert client.company("00126380")["acc_mt"] == "12"
    assert sleeps == [2, 4] and len(calls) == 3


# ── 워커의 미룸 처리 ─────────────────────────────────────

def test_worker_defers_without_failure_record(redis_client, settings, pool):
    def deferring(ctx, params):
        raise DeferJob("예산 초과", 3600)

    queue = JobQueue(redis_client, settings)
    queue.ensure_group()
    queue.enqueue(Job(type="demo.defer", params={"x": 1}))
    worker = Worker(queue, pool, {"demo.defer": deferring}, consumer="w")
    worker.run_once(block_ms=100)
    with pool.connection() as conn:
        runs = conn.execute("SELECT status, error_message FROM collection_run").fetchall()
        failures = conn.execute("SELECT count(*) FROM collection_failure").fetchone()[0]
    delayed = [Job.from_json(m) for m in redis_client.zrange(queue.delayed, 0, -1)]
    assert runs == [("DEFERRED", "미룸: 예산 초과")] and failures == 0
    assert [(j.type, j.attempt, j.params) for j in delayed] == [("demo.defer", 1, {"x": 1})]   # 시도 횟수 그대로
    assert redis_client.xpending(settings.job_stream, settings.job_group)["pending"] == 0


# ── 공시 목록: 예산이 회사 중간에 끝나면 ───────────────────

@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE disclosure, stock, company RESTART IDENTITY CASCADE")


def seed_companies(conn):
    for code in ("00126380", "00258801", "00999999"):
        conn.execute("INSERT INTO company (corp_code, name) VALUES (%s, %s)", (code, code))
    conn.commit()


def test_disclosure_job_defers_and_keeps_finished_companies(pool, clean_tables, redis_client, dart_settings,
                                                            monkeypatch):
    def handler(request):
        q = dict(request.url.params)
        return httpx.Response(200, json={"status": "000", "page_no": 1, "total_page": 1, "list": [
            {"corp_code": q["corp_code"], "report_nm": "사업보고서 (2025.12)", "rcept_no": f"2026031300{q['corp_code'][-4:]}",
             "flr_nm": "x", "rcept_dt": "20260313", "rm": ""}]})

    settings1 = dart_settings.model_copy(update={"dart_daily_budget": 1})   # 첫 회사만 부를 수 있음
    monkeypatch.setattr(dd, "client_factory", lambda ctx: client_with(redis_client, settings1, handler))
    params = {"corp_codes": ["00126380", "00258801"], "from": "2026-03-01", "to": "2026-03-31"}
    with pool.connection() as conn:
        seed_companies(conn)
        job = Job(type=dd.JOB_TYPE, params=params)
        run_id = start_run(conn, job.type, None, job.params)
        conn.commit()
        ctx = JobContext(conn, run_id, job, redis_client, settings1)
        with pytest.raises(DartBudgetExceeded):
            dd.handle(ctx, params)
        conn.rollback()
        saved = conn.execute("SELECT count(*) FROM disclosure").fetchone()[0]
        failures = conn.execute("SELECT count(*) FROM collection_failure").fetchone()[0]
    assert saved == 1 and failures == 0          # 첫 회사는 커밋됨, 두 번째는 실패가 아니라 미룸


def test_backfill_missing_enqueues_only_companies_without_disclosures(pool, clean_tables, redis_client, settings):
    with pool.connection() as conn:
        seed_companies(conn)
        cid = conn.execute("SELECT id FROM company WHERE corp_code = '00126380'").fetchone()[0]
        conn.execute("""INSERT INTO disclosure (rcept_no, company_id, report_name, rcept_date, available_date)
                        VALUES ('20260313000001', %s, '사업보고서', '2026-03-13', '2026-03-16')""", (cid,))
        conn.commit()
    queue = JobQueue(redis_client, settings, settings.job_backfill_stream)
    _backfill(argparse.Namespace(types=["dart.disclosure"], from_date=None, to_date="2026-12-26", limit=None,
                                 missing=True), settings, queue)
    jobs = [json.loads(f["job"]) for _, f in redis_client.xrange(queue.stream)]
    assert [j["params"]["corp_codes"] for j in jobs] == [["00258801"], ["00999999"]]
    with pytest.raises(SystemExit, match="missing"):
        _backfill(argparse.Namespace(types=["ls.daily_price"], from_date=None, to_date="2026-12-26", limit=None,
                                     missing=True), settings, queue)


# ── 회로 차단기 (#137) ──────────────────────────────────

def test_breaker_opens_after_three_failed_calls_and_skips_http(redis_client, dart_settings):
    from finminer_collector.sources.dart import BREAKER_KEY, BREAKER_THRESHOLD, MAX_ATTEMPTS, DartBlocked
    requests = []

    def down(request):
        requests.append(1)
        raise httpx.ConnectTimeout("timed out")

    client = client_with(redis_client, dart_settings.model_copy(update={"dart_daily_budget": 1000}), down)
    for _ in range(BREAKER_THRESHOLD - 1):
        with pytest.raises(httpx.ConnectTimeout):        # 1·2번째: 그냥 실패 (회사 하나 실패로 기록됨)
            client.company("00126380")
    with pytest.raises(DartBlocked) as e:                # 3번째: 차단기 열림 → 미룸
        client.company("00126380")
    assert isinstance(e.value, DeferJob) and e.value.delay_sec == 2 * 3600
    assert 0 < redis_client.ttl(BREAKER_KEY) <= 2 * 3600
    sent = len(requests)
    assert sent == BREAKER_THRESHOLD * MAX_ATTEMPTS
    with pytest.raises(DartBlocked, match="차단 중"):     # 차단 중: HTTP 요청 없이 바로 미룸
        client.company("00126380")
    assert len(requests) == sent


def test_success_resets_consecutive_failures(redis_client, dart_settings):
    from finminer_collector.sources.dart import BREAKER_KEY
    state = {"down": True}

    def flappy(request):
        if state["down"]:
            raise httpx.ConnectTimeout("timed out")
        return ok_company(request)

    client = client_with(redis_client, dart_settings.model_copy(update={"dart_daily_budget": 1000}), flappy)
    for down in (True, True, False, True, True):         # 실패 2 → 성공(초기화) → 실패 2: 아직 3번 연속 아님
        state["down"] = down
        if down:
            with pytest.raises(httpx.ConnectTimeout):
                client.company("00126380")
        else:
            client.company("00126380")
    assert redis_client.ttl(BREAKER_KEY) < 0              # 차단기 닫힘


# ── 백필 예산 (#179) ────────────────────────────────────

def test_backfill_client_stops_at_lower_budget_and_daily_keeps_going(redis_client, dart_settings):
    settings2 = dart_settings.model_copy(update={"dart_daily_budget": 5, "dart_backfill_budget": 2})
    backfill = client_with(redis_client, settings2, ok_company)
    backfill._budget = 2   # client_with는 backfill=False로 만든다: 같은 계산을 직접 확인
    assert DartClient(redis_client, settings2, http=httpx.Client(), backfill=True)._budget == 2
    assert DartClient(redis_client, settings2, http=httpx.Client())._budget == 5
    for _ in range(2):
        backfill.company("00126380")
    with pytest.raises(DartBudgetExceeded, match="백필 하루 호출 예산 2건|하루 호출 예산 2건"):
        backfill.company("00126380")
    daily = client_with(redis_client, settings2, ok_company)        # 같은 하루 카운터(3건 사용)
    daily.company("00126380")
    daily.company("00126380")                                        # 5건까지 매일 수집은 계속
    with pytest.raises(DartBudgetExceeded):
        daily.company("00126380")


def test_worker_marks_backfill_jobs(redis_client, settings, pool):
    seen = []

    def handler(ctx, params):
        seen.append((params["q"], ctx.backfill))
        return JobResult()

    collect = JobQueue(redis_client, settings)
    backfill = JobQueue(redis_client, settings, settings.job_backfill_stream)
    for q in (collect, backfill):
        q.ensure_group()
    collect.enqueue(Job(type="demo.mark", params={"q": "collect"}))
    backfill.enqueue(Job(type="demo.mark", params={"q": "backfill"}))
    worker = Worker(collect, pool, {"demo.mark": handler}, consumer="w", backfill_queue=backfill)
    worker.run_once(block_ms=100)
    worker.run_once(block_ms=100)
    assert seen == [("collect", False), ("backfill", True)]          # 우선 큐 먼저, 백필 표시
