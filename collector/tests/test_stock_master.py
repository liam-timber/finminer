"""종목 마스터 (t9945) 분류·DB 반영·안전장치·작업 핸들러 테스트. 실제 PostgreSQL 컨테이너."""

import json
from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import stock_master
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.ls import LsClient
from finminer_collector.stock_master import (
    AUTO_DELIST_REASON, MasterGuardError, MasterItem, apply, classify, parse_out_block,
)

D1, D2, D3 = date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23)


def raw(code, name, isin=None, etf="0"):
    return {"shcode": code, "hname": name, "expcode": isin or f"KR7{code}00{code[-1]}", "etfchk": etf,
            "nxt_chk": "0", "filler": ""}


def item(code, name, market="KOSPI", stock_type="COMMON", isin=None):
    return MasterItem(code, isin or f"KR7{code}00{code[-1]}", name, market, stock_type)


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE stock, company RESTART IDENTITY CASCADE")


def stocks(conn):
    return conn.execute(
        "SELECT stock_code, name, market, stock_type, delisted_date FROM stock ORDER BY id").fetchall()


def history(conn, code):
    return conn.execute(
        """SELECT h.valid_from, h.valid_to, h.name, h.market FROM stock_history h JOIN stock s ON s.id = h.stock_id
           WHERE s.stock_code = %s ORDER BY h.stock_id, h.valid_from""", (code,)).fetchall()


# ── 분류 (실제 t9945 응답에서 본 이름들) ───────────────────

@pytest.mark.parametrize(("row", "expected"), [
    (raw("000020", "동화약품"), "COMMON"),
    (raw("005935", "삼성전자우"), "PREFERRED"),
    (raw("00088K", "한화3우B"), "PREFERRED"),
    (raw("0004Y0", "디비금융제14호스팩"), "SPAC"),
    (raw("0041J0", "엘에스스팩1호"), "SPAC"),
    (raw("123450", "에스케이증권제14호기업인수목적"), "SPAC"),
    (raw("293940", "신한알파리츠"), "REIT"),
    (raw("088260", "이리츠코크렙"), "REIT"),
    (raw("088980", "맥쿼리인프라"), "OTHER"),
    (raw("950130", "엑세스바이오", isin="KR8840090003"), "COMMON"),   # 해외 기업
    # 이름만 보면 헷갈리는 일반 회사
    (raw("138040", "메리츠금융지주"), "COMMON"),
    (raw("369370", "블리츠웨이엔터테인먼트"), "COMMON"),
    (raw("123460", "아인스팩씨엔에스"), "COMMON"),
    (raw("159910", "에코글로우"), "COMMON"),
    # 제외
    (raw("069500", "KODEX 200", etf="1"), None),
    (raw("500029", "신한 레버리지 은 선물 ETN(H)", isin="KRG502400291"), None),
    (raw("0106J0", "대신 KOSPI200인덱스 X클래스"), None),
])
def test_classify(row, expected):
    assert classify(row) == expected


def test_parse_skips_excluded_and_sets_market():
    items = parse_out_block([raw("000020", "동화약품"), raw("069500", "KODEX 200", etf="1")], "KOSDAQ")
    assert items == [MasterItem("000020", "KR7000020000", "동화약품", "KOSDAQ", "COMMON")]


# ── DB 반영 ─────────────────────────────────────────────

def test_first_run_inserts_and_rerun_changes_nothing(pool, clean_tables):
    incoming = {"KOSPI": [item("000020", "동화약품"), item("005935", "삼성전자우", stock_type="PREFERRED")],
                "KOSDAQ": [item("0001A0", "덕양에너젠", market="KOSDAQ")]}
    with pool.connection() as conn:
        first = apply(conn, incoming, D1)
        again = apply(conn, incoming, D1)
        later = apply(conn, incoming, D2)
        rows = stocks(conn)
        assert history(conn, "000020") == [(D1, None, "동화약품", "KOSPI")]
        assert conn.execute("SELECT DISTINCT source FROM stock").fetchall() == [("LS",)]
    assert first.inserted == ["000020", "0001A0", "005935"]
    for summary in (again, later):
        assert (summary.inserted, summary.changed, summary.updated, summary.delisted) == ([], [], [], [])
    assert len(rows) == 3


def test_name_change_keeps_history(pool, clean_tables):
    """000040 KR모터스 → 다이나맥: 덮어쓰기 전에 이전 이름을 이력으로 남긴다."""
    with pool.connection() as conn:
        apply(conn, {"KOSPI": [item("000040", "KR모터스")], "KOSDAQ": []}, D1)
        summary = apply(conn, {"KOSPI": [item("000040", "다이나맥")], "KOSDAQ": []}, D2)
        assert stocks(conn) == [("000040", "다이나맥", "KOSPI", "COMMON", None)]
        assert history(conn, "000040") == [(D1, D2, "KR모터스", "KOSPI"), (D2, None, "다이나맥", "KOSPI")]
    assert summary.changed == ["000040"]


def test_market_move_kosdaq_to_kospi(pool, clean_tables):
    with pool.connection() as conn:
        apply(conn, {"KOSPI": [], "KOSDAQ": [item("247540", "에코프로비엠", market="KOSDAQ")]}, D1)
        apply(conn, {"KOSPI": [item("247540", "에코프로비엠")], "KOSDAQ": []}, D2)
        assert history(conn, "247540") == [(D1, D2, "에코프로비엠", "KOSDAQ"), (D2, None, "에코프로비엠", "KOSPI")]


def test_same_day_rerun_with_change_does_not_duplicate_history(pool, clean_tables):
    with pool.connection() as conn:
        apply(conn, {"KOSPI": [item("000040", "KR모터스")], "KOSDAQ": []}, D1)
        apply(conn, {"KOSPI": [item("000040", "다이나맥")], "KOSDAQ": []}, D2)
        apply(conn, {"KOSPI": [item("000040", "다이나맥2")], "KOSDAQ": []}, D2)  # 같은 날 다시
        assert history(conn, "000040") == [(D1, D2, "KR모터스", "KOSPI"), (D2, None, "다이나맥2", "KOSPI")]


def test_missing_stock_is_delisted_not_deleted(pool, clean_tables):
    with pool.connection() as conn:
        apply(conn, {"KOSPI": [item("000020", "동화약품"), item("000030", "폐지될종목")], "KOSDAQ": []}, D1)
        summary = apply(conn, {"KOSPI": [item("000020", "동화약품")], "KOSDAQ": []}, D2)
        assert stocks(conn)[1] == ("000030", "폐지될종목", "KOSPI", "COMMON", D2)
        assert conn.execute("SELECT delisting_reason FROM stock WHERE stock_code = '000030'").fetchone()[0] \
            == AUTO_DELIST_REASON
        assert history(conn, "000030") == [(D1, D2, "폐지될종목", "KOSPI")]
    assert summary.delisted == ["000030"]


def test_temporarily_missing_stock_is_revived(pool, clean_tables):
    with pool.connection() as conn:
        apply(conn, {"KOSPI": [item("000020", "동화약품"), item("000030", "잠깐빠짐")], "KOSDAQ": []}, D1)
        apply(conn, {"KOSPI": [item("000020", "동화약품")], "KOSDAQ": []}, D2)
        summary = apply(conn, {"KOSPI": [item("000020", "동화약품"), item("000030", "잠깐빠짐")], "KOSDAQ": []}, D3)
        assert [r[4] for r in stocks(conn)] == [None, None]
        assert conn.execute("SELECT count(*) FROM stock").fetchone()[0] == 2   # 새 행을 만들지 않음
        assert history(conn, "000030") == [(D1, None, "잠깐빠짐", "KOSPI")]
    assert summary.revived == ["000030"]


def test_reused_code_with_new_isin_creates_new_stock(pool, clean_tables):
    """종목코드 재사용: 옛 종목은 폐지로 남기고 새 종목을 따로 만든다 (생존자 편향 방지)."""
    with pool.connection() as conn:
        apply(conn, {"KOSPI": [item("123456", "옛종목", isin="KR7123456001")], "KOSDAQ": []}, D1)
        apply(conn, {"KOSPI": [item("123456", "새종목", isin="KR7123456999")], "KOSDAQ": []}, D2)
        assert stocks(conn) == [("123456", "옛종목", "KOSPI", "COMMON", D2), ("123456", "새종목", "KOSPI", "COMMON", None)]


def test_guard_blocks_mass_delisting(pool, clean_tables):
    full = [item(f"{i:05d}0", f"종목{i}") for i in range(1, 201)]
    with pool.connection() as conn:
        apply(conn, {"KOSPI": full, "KOSDAQ": []}, D1)
        with pytest.raises(MasterGuardError):
            apply(conn, {"KOSPI": full[:150], "KOSDAQ": []}, D2)   # 75%만 옴
        assert conn.execute("SELECT count(*) FROM stock WHERE delisted_date IS NULL").fetchone()[0] == 200
        summary = apply(conn, {"KOSPI": full[:190], "KOSDAQ": []}, D2)  # 95%는 정상 반영
    assert len(summary.delisted) == 10


def test_same_code_in_two_markets_is_rejected(pool, clean_tables):
    with pool.connection() as conn, pytest.raises(MasterGuardError):
        apply(conn, {"KOSPI": [item("000020", "A")], "KOSDAQ": [item("000020", "A", market="KOSDAQ")]}, D1)


# ── 작업 핸들러 ────────────────────────────────────────

class FakeT9945:
    def __init__(self, by_gubun):
        self.by_gubun = by_gubun
        self.gubuns = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86400})
        gubun = json.loads(request.content)["t9945InBlock"]["gubun"]
        self.gubuns.append(gubun)
        return httpx.Response(200, json={"rsp_cd": "00000", "t9945OutBlock": self.by_gubun[gubun]})


def test_handler_fetches_both_markets(pool, clean_tables, redis_client, settings, monkeypatch):
    ls_settings = settings.model_copy(update={
        "ls_app_key": SecretStr("k"), "ls_app_secret": SecretStr("s"), "ls_base_url": "https://ls.invalid"})
    fake = FakeT9945({"1": [raw("000020", "동화약품"), raw("069500", "KODEX 200", etf="1")],
                      "2": [raw("0001A0", "덕양에너젠")]})

    def factory(ctx):
        http = httpx.Client(base_url="https://ls.invalid", transport=httpx.MockTransport(fake.handler))
        client = LsClient(redis_client, ls_settings, http=http)
        client._buckets["t9945"]._limit = RateLimit(capacity=1000, refill_per_sec=1000)
        return client

    monkeypatch.setattr(stock_master, "client_factory", factory)
    assert HANDLERS["ls.stock_master"] is stock_master.handle
    job = Job(type="ls.stock_master", params={}, target_date="2026-12-21")
    with pool.connection() as conn:
        ctx = JobContext(conn, start_run(conn, job.type, job.target_date_value, {}), job, redis_client, ls_settings)
        result = stock_master.handle(ctx, {})
        rows = stocks(conn)
    assert fake.gubuns == ["1", "2"]
    assert rows == [("000020", "동화약품", "KOSPI", "COMMON", None), ("0001A0", "덕양에너젠", "KOSDAQ", "COMMON", None)]
    assert (result.total_count, result.success_count) == (2, 2)
