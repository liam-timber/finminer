"""DART 재무제표 (#17): 공시 목록 → 보고서, 연결 먼저·없으면 별도, SCE 제외, PIT(정정본), 버전·is_latest, 멱등."""

from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import dart_financial as df
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.dart import DartClient

SAMSUNG, SMALL = "00126380", "00999999"


def rows(rcept, *, q=False):
    """삼성전자형 응답 일부. SCE 행과 같은 계정 반복 행도 넣는다."""
    base = [
        {"rcept_no": rcept, "sj_div": "BS", "account_id": "ifrs-full_Assets", "account_nm": "자산총계",
         "thstrm_amount": "514531948000000", "ord": "7", "currency": "KRW"},
        {"rcept_no": rcept, "sj_div": "IS", "account_id": "dart_OperatingIncomeLoss", "account_nm": "영업이익",
         "thstrm_amount": "6606009000000", "ord": "6", "currency": "KRW",
         **({"thstrm_add_amount": "6606009000000"} if q else {})},
        {"rcept_no": rcept, "sj_div": "IS", "account_id": "-표준계정코드 미사용-", "account_nm": "기타", "thstrm_amount": "-",
         "ord": "9", "currency": "KRW"},
        {"rcept_no": rcept, "sj_div": "SCE", "account_id": "ifrs-full_Equity", "account_nm": "기말자본",
         "thstrm_amount": "1", "ord": "1", "currency": "KRW"},
        {"rcept_no": rcept, "sj_div": "BS", "account_id": "ifrs-full_Assets", "account_nm": "자산총계",
         "thstrm_amount": "999", "ord": "50", "currency": "KRW"},          # 같은 계정이 또 나옴 → 첫 행만
    ]
    return base


class FakeDart:
    def __init__(self, data):
        self.data = data          # (corp, year, reprt, fs) → rows
        self.calls: list[tuple] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        key = (q["corp_code"], int(q["bsns_year"]), q["reprt_code"], q["fs_div"])
        self.calls.append(key)
        got = self.data.get(key)
        if got is None:
            return httpx.Response(200, json={"status": "013", "message": "조회된 데이타가 없습니다."})
        return httpx.Response(200, json={"status": "000", "message": "정상", "list": got})


@pytest.fixture()
def dart_settings(settings):
    return settings.model_copy(update={"dart_api_key": SecretStr("test-key"), "dart_daily_budget": 1000})


def make_client(redis_client, dart_settings, fake):
    http = httpx.Client(base_url="https://opendart.fss.or.kr/api", transport=httpx.MockTransport(fake.handler))
    client = DartClient(redis_client, dart_settings, http=http, sleep=lambda s: None)
    client._bucket._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    return client


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE financial_item, financial_report, fs_account, disclosure, company RESTART IDENTITY CASCADE")


def company(conn, code, month=12):
    return conn.execute("INSERT INTO company (corp_code, name, fiscal_month) VALUES (%s, %s, %s) RETURNING id",
                        (code, code, month)).fetchone()[0]


def disclosure(conn, cid, rcept, name, rcept_date, available, correction=False):
    conn.execute("""INSERT INTO disclosure (rcept_no, company_id, report_name, category, rcept_date, available_date,
                                            is_correction) VALUES (%s, %s, %s, 'PERIODIC', %s, %s, %s)""",
                 (rcept, cid, name, rcept_date, available, correction))


def run(conn, redis_client, dart_settings, params, target_date=None):
    job = Job(type=df.JOB_TYPE, params=params, target_date=target_date)
    run_id = start_run(conn, job.type, job.target_date_value, job.params)
    conn.commit()
    return df.handle(JobContext(conn, run_id, job, redis_client, dart_settings), params)


def reports(conn):
    return conn.execute(
        """SELECT c.corp_code, f.fiscal_year, f.report_code, f.fs_div, f.period_end, d.rcept_no, f.available_date,
                  f.first_available_date, f.is_latest, f.source
           FROM financial_report f JOIN company c ON c.id = f.company_id JOIN disclosure d ON d.id = f.disclosure_id
           ORDER BY 1, 5, 3, 6""").fetchall()


# ── 규칙 ──────────────────────────────────────────────

@pytest.mark.parametrize("name, month, expected", [
    ("사업보고서 (2024.12)", 12, ("ANNUAL", date(2024, 12, 31), 2024)),
    ("[기재정정]사업보고서 (2024.12)", 12, ("ANNUAL", date(2024, 12, 31), 2024)),
    ("반기보고서 (2024.06)", 12, ("H1", date(2024, 6, 30), 2024)),
    ("분기보고서 (2024.03)", 12, ("Q1", date(2024, 3, 31), 2024)),
    ("분기보고서 (2024.09)", 12, ("Q3", date(2024, 9, 30), 2024)),
    ("분기보고서 (2024.06)", 3, ("Q1", date(2024, 6, 30), 2025)),   # 3월 결산: 6월 = 1분기, 사업연도는 2025년 3월에 끝남
    ("사업보고서 (2025.03)", 3, ("ANNUAL", date(2025, 3, 31), 2025)),
    ("주요사항보고서(자기주식취득결정)", 12, None),
])
def test_parse_report_name(name, month, expected):
    assert df.parse_report_name(name, month) == expected


# ── 작업 ──────────────────────────────────────────────

def test_backfill_uses_latest_version_with_conservative_dates(pool, clean_tables, redis_client, dart_settings,
                                                              monkeypatch):
    # 삼성전자 2024 사업보고서: 원본 03-11 → 정정 2026-12-28. API는 정정본만 준다 (#17 실측)
    # 소형사: 연결 없음 → 별도. 2014 사업보고서는 범위 밖 (2015부터)
    fake = FakeDart({
        (SAMSUNG, 2024, "11011", "CFS"): rows("20261228000001"),
        (SAMSUNG, 2024, "11013", "CFS"): rows("20240515000001", q=True),
        (SMALL, 2024, "11011", "OFS"): rows("20250320000002"),
    })
    monkeypatch.setattr(df, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    assert HANDLERS[df.JOB_TYPE] is df.handle
    with pool.connection() as conn:
        s, m = company(conn, SAMSUNG), company(conn, SMALL)
        disclosure(conn, s, "20250311001085", "사업보고서 (2024.12)", "2025-03-11", "2025-03-12")
        disclosure(conn, s, "20261228000001", "[기재정정]사업보고서 (2024.12)", "2026-12-28", "2026-12-29", True)
        disclosure(conn, s, "20240515000001", "분기보고서 (2024.03)", "2024-05-15", "2024-05-16")
        disclosure(conn, s, "20150330000001", "사업보고서 (2014.12)", "2015-03-30", "2015-03-31")
        disclosure(conn, m, "20250320000002", "사업보고서 (2024.12)", "2025-03-20", "2025-03-21")
        conn.commit()
        result = run(conn, redis_client, dart_settings, {"corp_codes": [SAMSUNG, SMALL], "from": "2015-01-01"})
        got = reports(conn)
        items = dict(conn.execute(
            """SELECT a.statement_type || ':' || a.account_name, i.amount FROM financial_item i
               JOIN fs_account a ON a.id = i.fs_account_id JOIN financial_report f ON f.id = i.financial_report_id
               JOIN disclosure d ON d.id = f.disclosure_id WHERE d.rcept_no = '20261228000001'""").fetchall())
        q1 = conn.execute(
            """SELECT i.amount, i.cumulative_amount FROM financial_item i JOIN fs_account a ON a.id = i.fs_account_id
               JOIN financial_report f ON f.id = i.financial_report_id
               WHERE f.report_code = 'Q1' AND a.account_name = '영업이익'""").fetchone()
        calls_first = len(fake.calls)
        again = run(conn, redis_client, dart_settings, {"corp_codes": [SAMSUNG, SMALL], "from": "2015-01-01"})
    assert (result.total_count, result.success_count) == (3, 3)
    assert got == [
        (SAMSUNG, 2024, "Q1", "CFS", date(2024, 3, 31), "20240515000001", date(2024, 5, 16), date(2024, 5, 16), True, "DART"),
        # 정정본: available_date는 정정일(보수적), first_available_date는 원본 공시일
        (SAMSUNG, 2024, "ANNUAL", "CFS", date(2024, 12, 31), "20261228000001", date(2026, 12, 29), date(2025, 3, 12), True, "DART"),
        (SMALL, 2024, "ANNUAL", "OFS", date(2024, 12, 31), "20250320000002", date(2025, 3, 21), date(2025, 3, 21), True, "DART"),
    ]
    assert items == {"BS:자산총계": 514531948000000, "IS:영업이익": 6606009000000, "IS:기타": None}   # SCE 없음, 겹친 계정은 첫 행
    assert q1 == (6606009000000, 6606009000000)                       # 3개월과 누적
    assert (SMALL, 2024, "11011", "CFS") in fake.calls                  # 연결 먼저 시도
    assert calls_first == 4 and len(fake.calls) == 4                    # 다시 돌려도 이미 받은 최신 버전은 안 부름
    assert again.total_count == 0


def test_daily_new_correction_adds_version_and_flips_latest(pool, clean_tables, redis_client, dart_settings,
                                                           monkeypatch):
    fake = FakeDart({(SAMSUNG, 2024, "11011", "CFS"): rows("20250311001085")})
    monkeypatch.setattr(df, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    with pool.connection() as conn:
        s = company(conn, SAMSUNG)
        disclosure(conn, s, "20250311001085", "사업보고서 (2024.12)", "2025-03-11", "2025-03-12")
        conn.commit()
        run(conn, redis_client, dart_settings, {"lookback_days": 7}, target_date="2025-03-12")   # 원본이 올라온 날
        # 한참 뒤 정정본이 올라옴 → API는 정정본을 준다
        disclosure(conn, s, "20250601000009", "[기재정정]사업보고서 (2024.12)", "2025-06-01", "2025-06-02", True)
        conn.commit()
        fake.data[(SAMSUNG, 2024, "11011", "CFS")] = rows("20250601000009")
        run(conn, redis_client, dart_settings, {"lookback_days": 7}, target_date="2025-06-02")
        got = reports(conn)
    assert [(r[5], r[6], r[7], r[8]) for r in got] == [
        ("20250311001085", date(2025, 3, 12), date(2025, 3, 12), False),   # 원본 버전은 남고 최신 아님
        ("20250601000009", date(2025, 6, 2), date(2025, 3, 12), True),     # 정정 버전이 최신
    ]


def test_unknown_response_rcept_is_skipped_for_later(pool, clean_tables, redis_client, dart_settings, monkeypatch):
    fake = FakeDart({(SAMSUNG, 2024, "11011", "CFS"): rows("20990101000000")})   # 공시 목록에 아직 없는 정정본
    monkeypatch.setattr(df, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    with pool.connection() as conn:
        s = company(conn, SAMSUNG)
        disclosure(conn, s, "20250311001085", "사업보고서 (2024.12)", "2025-03-11", "2025-03-12")
        conn.commit()
        result = run(conn, redis_client, dart_settings, {"corp_codes": [SAMSUNG]})
        assert reports(conn) == []
    assert (result.total_count, result.success_count) == (1, 0)
