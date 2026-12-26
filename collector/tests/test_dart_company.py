"""DART 회사 마스터·종목 매핑 (#125): corpCode.xml 파싱, 보통주·우선주 연결, 결산월, 멱등, 오류.

가짜 DART 서버(httpx.MockTransport) + 실제 PostgreSQL·Redis 컨테이너.
"""

import io
import zipfile

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import dart_company as dc
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.base import ForbiddenEndpointError
from finminer_collector.sources.dart import DartApiError, DartBudgetExceeded, DartClient, parse_corp_codes

def _started(conn, run_id):
    """워커처럼 실행 기록(RUNNING)을 먼저 커밋한다 (#133: 대상마다 커밋·실패 대상 롤백이 이 행을 지우지 않게)."""
    conn.commit()
    return run_id


CORPS = [  # (고유번호, 회사명, 영문명, 상장 보통주 종목코드)
    ("00126380", "삼성전자", "SAMSUNG ELECTRONICS CO,.LTD", "005930"),
    ("00258801", "카카오", "Kakao Corp.", "035720"),
    ("00999999", "비상장회사", None, ""),
]


def corp_zip(corps=CORPS) -> bytes:
    items = "".join(
        f"<list><corp_code>{c}</corp_code><corp_name>{n}</corp_name>"
        + (f"<corp_eng_name>{e}</corp_eng_name>" if e else "")
        + f"<stock_code>{s}</stock_code><modify_date>20261201</modify_date></list>"
        for c, n, e, s in corps)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CORPCODE.xml", f'<?xml version="1.0" encoding="UTF-8"?><result>{items}</result>')
    return buf.getvalue()


class FakeDart:
    def __init__(self, corps=CORPS, months=None, fail_codes=()):
        self.zip = corp_zip(corps)
        self.months = months or {"00126380": "12", "00258801": "12"}
        self.fail_codes = set(fail_codes)
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.params["crtfc_key"] == "test-key"
        self.calls.append(request.url.path)
        if request.url.path == "/api/corpCode.xml":
            return httpx.Response(200, content=self.zip)
        code = request.url.params["corp_code"]
        if code in self.fail_codes:
            return httpx.Response(503)
        if code not in self.months:
            return httpx.Response(200, json={"status": "013", "message": "조회된 데이타가 없습니다."})
        return httpx.Response(200, json={"status": "000", "corp_code": code, "acc_mt": self.months[code],
                                         "corp_name_eng": "ENG " + code})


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
        conn.execute("TRUNCATE stock, company RESTART IDENTITY CASCADE")


def insert_stock(conn, code, isin, name, *, stock_type="COMMON", delisted=None) -> int:
    return conn.execute(
        """INSERT INTO stock (stock_code, isin, name, market, stock_type, delisted_date, source)
           VALUES (%s, %s, %s, 'KOSPI', %s, %s, 'LS') RETURNING id""",
        (code, isin, name, stock_type, delisted)).fetchone()[0]


def run(conn, redis_client, dart_settings, params=None):
    job = Job(type=dc.JOB_TYPE, params=params or {})
    ctx = JobContext(conn, _started(conn, start_run(conn, job.type, None, job.params)), job, redis_client, dart_settings)
    return dc.handle(ctx, job.params)


# ── 파싱·연결 규칙 ─────────────────────────────────────

def test_parse_corp_codes_and_error_xml():
    corps = parse_corp_codes(corp_zip())
    assert [(c.corp_code, c.stock_code) for c in corps] == [("00126380", "005930"), ("00258801", "035720"),
                                                            ("00999999", None)]
    assert corps[0].corp_eng_name == "SAMSUNG ELECTRONICS CO,.LTD" and corps[2].corp_eng_name is None
    err = b'<?xml version="1.0" encoding="UTF-8"?><result><status>010</status><message>key</message></result>'
    with pytest.raises(DartApiError) as e:
        parse_corp_codes(err)
    assert e.value.status == "010"
    limit = b'<?xml version="1.0" encoding="UTF-8"?><result><status>020</status><message>limit</message></result>'
    with pytest.raises(DartBudgetExceeded):     # 요청 제한 초과는 실패가 아니라 다음 날로 미룸 (#135)
        parse_corp_codes(limit)


def test_issuer_of():
    assert dc.issuer_of("KR7005930003") == dc.issuer_of("KR7005931001") == "00593"
    assert dc.issuer_of("") is None and dc.issuer_of("US0000000000") is None


def test_match_common_preferred_and_skips_delisted():
    corps = parse_corp_codes(corp_zip())
    stocks = [
        dc.StockRow(1, "005930", "KR7005930003", "삼성전자", False, None),
        dc.StockRow(2, "005935", "KR7005931001", "삼성전자우", False, None),     # 우선주: ISIN 발행회사로
        dc.StockRow(3, "035720", "KR7035720002", "옛 종목", True, None),          # 폐지된 같은 코드: 연결 안 함
        dc.StockRow(4, "035720", "KR7035720002", "카카오", False, None),
        dc.StockRow(5, "123450", "KR7123450001", "모르는종목", False, None),
    ]
    matched, unmatched = dc.match(stocks, corps)
    assert {k: v.corp_code for k, v in matched.items()} == {1: "00126380", 2: "00126380", 4: "00258801"}
    assert [s.id for s in unmatched] == [5]


# ── 작업 ──────────────────────────────────────────────

def test_handler_links_stocks_and_is_idempotent(pool, clean_tables, redis_client, dart_settings, monkeypatch):
    fake = FakeDart(months={"00126380": "12", "00258801": "03"})
    monkeypatch.setattr(dc, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    assert HANDLERS[dc.JOB_TYPE] is dc.handle
    with pool.connection() as conn:
        s1 = insert_stock(conn, "005930", "KR7005930003", "삼성전자")
        s2 = insert_stock(conn, "005935", "KR7005931001", "삼성전자우", stock_type="PREFERRED")
        s3 = insert_stock(conn, "035720", "KR7035720002", "카카오")
        s4 = insert_stock(conn, "123450", "KR7123450001", "모르는종목")
        result = run(conn, redis_client, dart_settings)
        companies = conn.execute(
            "SELECT corp_code, name, name_en, fiscal_month FROM company ORDER BY corp_code").fetchall()
        links = dict(conn.execute(
            "SELECT s.id, c.corp_code FROM stock s LEFT JOIN company c ON c.id = s.company_id").fetchall())

        calls_before = len(fake.calls)
        again = run(conn, redis_client, dart_settings)            # 두 번째: 새 회사 없음 → 기업개황 안 부름
        assert len(fake.calls) - calls_before == 1                # corpCode.xml 1번만
        assert conn.execute("SELECT count(*) FROM company").fetchone()[0] == 2
    assert (result.total_count, result.success_count) == (4, 3) and again.success_count == 3
    assert companies == [("00126380", "삼성전자", "SAMSUNG ELECTRONICS CO,.LTD", 12),
                         ("00258801", "카카오", "Kakao Corp.", 3)]
    assert links == {s1: "00126380", s2: "00126380", s3: "00258801", s4: None}   # 비상장 회사는 만들지 않음


def test_profile_failure_is_recorded_and_others_continue(pool, clean_tables, redis_client, dart_settings,
                                                         monkeypatch):
    fake = FakeDart(months={"00126380": "12", "00258801": "06"}, fail_codes={"00126380"})
    monkeypatch.setattr(dc, "client_factory", lambda ctx: make_client(redis_client, dart_settings, fake))
    with pool.connection() as conn:
        insert_stock(conn, "005930", "KR7005930003", "삼성전자")
        insert_stock(conn, "035720", "KR7035720002", "카카오")
        run(conn, redis_client, dart_settings)
        months = dict(conn.execute("SELECT corp_code, fiscal_month FROM company").fetchall())
        failures = conn.execute("SELECT target_key, tr_id FROM collection_failure").fetchall()
    assert months == {"00126380": 12, "00258801": 6}             # 실패한 회사는 기본값 12 그대로
    assert failures == [("00126380", "company.json")]


def test_client_requires_key_and_blocks_other_paths(redis_client, settings):
    with pytest.raises(RuntimeError, match="DART_API_KEY"):
        DartClient(redis_client, settings)
    client = DartClient(redis_client, settings.model_copy(update={"dart_api_key": SecretStr("k")}),
                        http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))))
    with pytest.raises(ForbiddenEndpointError):
        client.get("/fnlttSinglAcntAll.json")   # 아직 허용하지 않은 경로
    client.close()
