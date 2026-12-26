"""DART 공시 목록 (#16): 분류·정정 판단, 다음 거래일, 시장 전체 기간 나누기, 회사별·시장 전체 작업, 백필 넣기.

가짜 DART 서버(httpx.MockTransport) + 실제 PostgreSQL·Redis 컨테이너.
"""

import argparse
from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import dart_disclosure as dd
from finminer_collector.__main__ import _backfill
from finminer_collector.jobqueue import Job, JobContext, JobQueue
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.retry_failures import TARGET_PARAMS
from finminer_collector.runs import start_run
from finminer_collector.sources.dart import DartClient


def _started(conn, run_id):
    """워커처럼 실행 기록(RUNNING)을 먼저 커밋한다 (#133: 대상마다 커밋·실패 대상 롤백이 이 행을 지우지 않게)."""
    conn.commit()
    return run_id


@pytest.mark.parametrize(("name", "expected"), [
    ("사업보고서 (2025.12)", ("PERIODIC", False)),
    ("[기재정정]사업보고서 (2025.12)", ("PERIODIC", True)),
    ("분기보고서 (2026.09)", ("PERIODIC", False)),
    ("현금ㆍ현물배당결정", ("DIVIDEND", False)),
    ("[기재정정]현금ㆍ현물배당결정", ("DIVIDEND", True)),
    ("주요사항보고서(유상증자결정)", ("CORPORATE_ACTION", False)),
    ("주식분할결정", ("CORPORATE_ACTION", False)),
    ("회사합병결정", ("CORPORATE_ACTION", False)),
    ("투자주의종목지정", ("DESIGNATION", False)),
    ("관리종목지정(감사의견거절)", ("DESIGNATION", False)),       # 감사 '감자'로 잘못 잡히지 않게 지정 먼저
    ("임원ㆍ주요주주특정증권등소유상황보고서", ("OTHER", False)),
    ("[첨부정정]주식등의대량보유상황보고서(일반)", ("OTHER", True)),
])
def test_classify(name, expected):
    assert dd.classify(name) == expected


def test_next_trading_day_uses_calendar_then_weekdays():
    days = dd.TradingDays([date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 28)])
    assert days.next_after(date(2026, 12, 23)) == date(2026, 12, 24)
    assert days.next_after(date(2026, 12, 24)) == date(2026, 12, 28)   # 12/25 휴장·주말 건너뜀
    assert days.next_after(date(2026, 12, 26)) == date(2026, 12, 28)   # 토요일 접수
    assert days.next_after(date(2027, 1, 1)) == date(2027, 1, 4)       # 달력 밖(금): 다음 평일


def test_market_windows_are_at_most_90_days():
    windows = dd.market_windows(date(2026, 1, 1), date(2026, 12, 31))
    assert windows[0] == (date(2026, 1, 1), date(2026, 3, 31)) and windows[-1][1] == date(2026, 12, 31)
    assert all((e - s).days < 90 for s, e in windows)
    assert dd.market_windows(date(2026, 12, 20), date(2026, 12, 26)) == [(date(2026, 12, 20), date(2026, 12, 26))]


# ── 가짜 DART ───────────────────────────────────────────

def item(rcept_no, corp_code, name, rcept_dt, rm=""):
    return {"corp_code": corp_code, "corp_name": "회사", "stock_code": "", "corp_cls": "Y", "report_nm": name,
            "rcept_no": rcept_no, "flr_nm": "제출인", "rcept_dt": rcept_dt, "rm": rm}


class FakeDart:
    def __init__(self, items, fail_codes=()):
        self.items = items
        self.fail_codes = set(fail_codes)
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        self.requests.append(q)
        if q.get("corp_code") in self.fail_codes:
            return httpx.Response(200, json={"status": "100", "message": "필드의 부적절한 값입니다."})
        rows = [i for i in self.items if q["bgn_de"] <= i["rcept_dt"] <= q["end_de"]
                and (not q.get("corp_code") or i["corp_code"] == q["corp_code"])
                and (not q.get("corp_cls") or i["corp_cls"] == q["corp_cls"])]
        if not rows:
            return httpx.Response(200, json={"status": "013", "message": "조회된 데이타가 없습니다."})
        size, page = int(q["page_count"]), int(q["page_no"])
        total_page = (len(rows) + size - 1) // size
        return httpx.Response(200, json={"status": "000", "page_no": page, "total_page": total_page,
                                         "total_count": len(rows), "list": rows[(page - 1) * size: page * size]})


@pytest.fixture()
def dart_settings(settings):
    return settings.model_copy(update={"dart_api_key": SecretStr("test-key")})


def make_client(redis_client, dart_settings, fake) -> DartClient:
    http = httpx.Client(base_url="https://opendart.fss.or.kr/api", transport=httpx.MockTransport(fake.handler))
    client = DartClient(redis_client, dart_settings, http=http, sleep=lambda s: None)
    client._bucket._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    return client


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE disclosure, stock, company RESTART IDENTITY CASCADE")


def seed(conn):
    for code, name in (("00126380", "삼성전자"), ("00258801", "카카오")):
        conn.execute("INSERT INTO company (corp_code, name) VALUES (%s, %s)", (code, name))
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO trading_calendar (trade_date, is_open) VALUES (%s, %s)",
                        [(date(2026, 3, d), date(2026, 3, d).weekday() < 5) for d in range(1, 32)])


def run(conn, redis_client, dart_settings, params, target_date=None):
    job = Job(type=dd.JOB_TYPE, params=params, target_date=target_date)
    ctx = JobContext(conn, _started(conn, start_run(conn, job.type, None, job.params)), job, redis_client, dart_settings)
    return dd.handle(ctx, params)


def test_per_company_backfill_pages_and_is_idempotent(pool, clean_tables, redis_client, dart_settings, monkeypatch):
    items = [item(f"20260313{n:06d}", "00126380", "임원ㆍ주요주주특정증권등소유상황보고서", "20260313") for n in range(150)]
    items += [item("20260313999990", "00126380", "현금ㆍ현물배당결정", "20260313", rm="정"),   # 원본 (나중에 정정됨)
              item("20260316000001", "00126380", "[기재정정]현금ㆍ현물배당결정", "20260316")]
    fake = FakeDart(items)
    monkeypatch.setattr(dd, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    assert HANDLERS[dd.JOB_TYPE] is dd.handle and TARGET_PARAMS[dd.JOB_TYPE] == "corp_codes"
    params = {"corp_codes": ["00126380"], "from": "2001-01-01", "to": "2026-03-31"}
    with pool.connection() as conn:
        seed(conn)
        result = run(conn, redis_client, dart_settings, params)
        run(conn, redis_client, dart_settings, params)
        count = conn.execute("SELECT count(*) FROM disclosure").fetchone()[0]
        div = conn.execute("""SELECT rcept_no, category, is_correction, remark, rcept_date, available_date
                              FROM disclosure WHERE category = 'DIVIDEND' ORDER BY rcept_no""").fetchall()
    assert (result.total_count, result.success_count) == (1, 1)
    assert count == 152                                           # 2페이지 + 2건, 두 번 돌려도 같음
    assert [r["last_reprt_at"] for r in fake.requests] == ["N"] * len(fake.requests)
    assert div == [("20260313999990", "DIVIDEND", False, "정", date(2026, 3, 13), date(2026, 3, 16)),  # 금 → 월
                   ("20260316000001", "DIVIDEND", True, None, date(2026, 3, 16), date(2026, 3, 17))]


def test_market_mode_uses_both_markets_and_skips_other_companies(pool, clean_tables, redis_client, dart_settings,
                                                                 monkeypatch):
    items = [item("20260325000001", "00126380", "사업보고서 (2025.12)", "20260325"),
             item("20260325000002", "99999999", "사업보고서 (2025.12)", "20260325"),    # 우리 회사 아님
             {**item("20260326000001", "00258801", "주식분할결정", "20260326"), "corp_cls": "K"}]
    fake = FakeDart(items)
    monkeypatch.setattr(dd, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    with pool.connection() as conn:
        seed(conn)
        result = run(conn, redis_client, dart_settings, {"lookback_days": 7}, target_date="2026-03-27")
        rows = conn.execute("SELECT rcept_no, category FROM disclosure ORDER BY rcept_no").fetchall()
    assert sorted(r["corp_cls"] for r in fake.requests) == ["K", "Y"]
    assert {(r["bgn_de"], r["end_de"]) for r in fake.requests} == {("20260320", "20260327")}
    assert rows == [("20260325000001", "PERIODIC"), ("20260326000001", "CORPORATE_ACTION")]
    assert result.success_count == 2


def test_company_failure_is_recorded_and_others_continue(pool, clean_tables, redis_client, dart_settings, monkeypatch):
    fake = FakeDart([item("20260313000001", "00258801", "사업보고서 (2025.12)", "20260313")], fail_codes={"00126380"})
    monkeypatch.setattr(dd, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    with pool.connection() as conn:
        seed(conn)
        result = run(conn, redis_client, dart_settings,
                     {"corp_codes": ["00126380", "00258801"], "from": "2026-03-01", "to": "2026-03-31"})
        failures = conn.execute("SELECT target_key, tr_id FROM collection_failure").fetchall()
        count = conn.execute("SELECT count(*) FROM disclosure").fetchone()[0]
    assert (result.total_count, result.success_count) == (2, 1) and count == 1
    assert failures == [("00126380", "list.json")]


def test_backfill_enqueues_one_job_per_company(pool, clean_tables, redis_client, settings):
    with pool.connection() as conn:
        seed(conn)
    queue = JobQueue(redis_client, settings, settings.job_backfill_stream)
    _backfill(argparse.Namespace(types=["dart.disclosure"], from_date=None, to_date="2026-12-26", limit=None),
              settings, queue)
    jobs = [Job.from_json(f["job"]) for _, f in redis_client.xrange(queue.stream)]
    assert [(j.type, j.params["corp_codes"], j.params["from"]) for j in jobs] == [
        ("dart.disclosure", ["00126380"], "2001-01-01"), ("dart.disclosure", ["00258801"], "2001-01-01")]
    with pytest.raises(SystemExit, match="따로"):
        _backfill(argparse.Namespace(types=["dart.disclosure", "ls.daily_price"], from_date=None,
                                     to_date="2026-12-26", limit=None), settings, queue)
