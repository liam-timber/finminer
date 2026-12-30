"""배당 (#18): 공공데이터포털 주식배당정보 → dividend.

가짜 data.go.kr 서버(httpx.MockTransport) + 실제 PostgreSQL·Redis 컨테이너.
"""

from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import dividend as dv
from finminer_collector.jobqueue import DeferJob, Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.base import ForbiddenEndpointError
from finminer_collector.sources.datagokr import DIVIDEND_PATH, DataGoKrApiError, DataGoKrClient

SAMSUNG, SAMSUNG_PREF, CELLTRION = "KR7005930003", "KR7005931001", "KR7068270008"


def item(isin, record, code, *, amount="0", cash_rate="0", stock_rate="0", month="12", paid="", handed="",
         grdn="0"):
    return {"basDt": "20261226", "isinCd": isin, "isinCdNm": isin, "stckDvdnRcd": code, "stckStacMd": month,
            "dvdnBasDt": record, "cashDvdnPayDt": paid, "stckHndvDt": handed, "stckGenrDvdnAmt": amount,
            "stckGrdnDvdnAmt": grdn, "stckGenrCashDvdnRt": cash_rate, "stckGenrDvdnRt": stock_rate,
            "stckParPrc": "100"}


ITEMS = [
    item(SAMSUNG, "20241231", "02", amount="361", cash_rate="361", paid="20250417", grdn="5"),   # 결산 현금
    item(SAMSUNG, "20250630", "02", amount="361", cash_rate="361", paid="20250820"),             # 중간 (6월)
    item(SAMSUNG, "20250930", "02", amount="361", cash_rate="361"),                               # 분기
    item(SAMSUNG_PREF, "20241231", "02", amount="361.5", cash_rate="361.5"),                     # 우선주
    item(SAMSUNG, "19901231", "02", cash_rate="13"),                       # 금액 0, 배당률만 (옛 행) → 건너뜀
    item(SAMSUNG, "20231231", "04"),                                       # 무배당 → 건너뜀
    item(CELLTRION, "20241231", "03", amount="750", cash_rate="750", stock_rate="5", paid="20250423",
         handed="20250414"),                                               # 동시배당 → 현금·주식 두 행
    item(CELLTRION, "20221231", "01", stock_rate="0.5", handed="20230410"),  # 주식배당 0.005주
    item(CELLTRION, "20211231", "01"),                                     # 주식배당인데 배당률 0 → 건너뜀
    item("KR7999999998", "20241231", "02", amount="100"),                  # 비상장 → 건너뜀
]


class FakeDataGoKr:
    def __init__(self, items, page_rows=4, total=None, body=None):
        self.items, self.page_rows, self.total, self.body = items, page_rows, total, body
        self.pages: list[int] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == DIVIDEND_PATH and request.url.params["serviceKey"] == "test-key"
        if self.body is not None:
            return httpx.Response(200, text=self.body)
        page = int(request.url.params["pageNo"])
        self.pages.append(page)
        chunk = self.items[(page - 1) * self.page_rows: page * self.page_rows]
        return httpx.Response(200, json={"response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
            "body": {"numOfRows": self.page_rows, "pageNo": page,
                     "totalCount": self.total if self.total is not None else len(self.items),
                     "items": {"item": chunk}}}})


@pytest.fixture()
def gokr_settings(settings):
    return settings.model_copy(update={"data_go_kr_service_key": SecretStr("test-key")})


def make_client(redis_client, gokr_settings, fake) -> DataGoKrClient:
    http = httpx.Client(base_url="https://apis.data.go.kr", transport=httpx.MockTransport(fake.handler))
    client = DataGoKrClient(redis_client, gokr_settings, http=http, sleep=lambda s: None)
    client._bucket._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    # 실제 PAGE_ROWS(1만) 대신 가짜 서버의 페이지 크기로 페이지 처리를 시험한다
    return client


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE dividend, trading_calendar, stock, company RESTART IDENTITY CASCADE")


def seed(conn):
    ids = {}
    for code, isin, stype in (("005930", SAMSUNG, "COMMON"), ("005935", SAMSUNG_PREF, "PREFERRED"),
                              ("068270", CELLTRION, "COMMON")):
        ids[isin] = conn.execute(
            "INSERT INTO stock (stock_code, isin, name, market, stock_type, source) VALUES (%s, %s, %s, 'KOSPI', %s, 'LS') "
            "RETURNING id", (code, isin, code, stype)).fetchone()[0]
    d, days = date(1990, 1, 1), []
    while d <= date(2027, 12, 31):          # 평일을 거래일로, 12/31은 연말 휴장 (배당락일이 앞당겨지는지 시험, #145)
        days.append((d, d.weekday() < 5 and not (d.month == 12 and d.day == 31)))
        d += timedelta(days=1)
    conn.execute("INSERT INTO trading_calendar (trade_date, is_open) SELECT * FROM unnest(%s::date[], %s::boolean[])",
                 ([x for x, _ in days], [y for _, y in days]))
    conn.commit()
    return ids


def run(conn, redis_client, gokr_settings):
    job = Job(type=dv.JOB_TYPE, params={})
    run_id = start_run(conn, job.type, None, job.params)
    conn.commit()
    return dv.handle(JobContext(conn, run_id, job, redis_client, gokr_settings), job.params)


def rows(conn):
    return conn.execute(
        """SELECT s.isin, d.record_date, d.dividend_kind, d.dividend_type, d.fiscal_year, d.ex_dividend_date,
                  d.payment_date, d.dividend_per_share, d.dividend_rate, d.source
           FROM dividend d JOIN stock s ON s.id = d.stock_id ORDER BY 1, 2, 4""").fetchall()


# ── 규칙 ──────────────────────────────────────────────

@pytest.mark.parametrize("record, month, expected", [
    (date(2024, 12, 31), 12, ("ANNUAL", 2024)),
    (date(2025, 6, 30), 12, ("INTERIM", 2025)),
    (date(2025, 3, 31), 12, ("QUARTERLY", 2025)),
    (date(2025, 9, 30), 12, ("QUARTERLY", 2025)),
    (date(2027, 2, 22), 12, ("QUARTERLY", 2027)),  # 다른 기준일을 보지 않으면 분기 (늦은 결산은 late_annual_dates)
    (date(2025, 3, 31), 3, ("ANNUAL", 2025)),      # 3월 결산
    (date(2024, 9, 30), 3, ("INTERIM", 2025)),     # 3월 결산의 중간 → 2025년 3월에 끝나는 사업연도
    (date(2024, 12, 31), None, ("ANNUAL", 2024)),  # 결산월 없으면 12월로
])
def test_classify(record, month, expected):
    assert dv.classify(record, month) == expected


def test_classify_late_annual_uses_previous_fiscal_year():
    assert dv.classify(date(2027, 2, 22), 12, late_annual=True) == ("ANNUAL", 2026)
    assert dv.classify(date(2026, 3, 31), 12, late_annual=True) == ("ANNUAL", 2025)
    assert dv.classify(date(2025, 5, 20), 3, late_annual=True) == ("ANNUAL", 2025)   # 3월 결산


def test_late_annual_dates_for_moved_year_end_dividend():
    # 포스코홀딩스형 (#155): 2023년까지 12/31 결산, 2024년부터 결산배당 기준일을 이듬해 2월 말로, 분기배당은 그대로
    posco = {date(2023, 3, 31): 12, date(2023, 6, 30): 12, date(2023, 9, 30): 12, date(2023, 12, 31): 12,
             date(2024, 3, 31): 12, date(2024, 6, 30): 12, date(2024, 9, 30): 12,
             date(2025, 2, 28): 12,                                   # 2024 결산 (월말)
             date(2025, 3, 31): 12, date(2025, 6, 30): 12, date(2025, 9, 30): 12,
             date(2026, 2, 27): 12}                                   # 2025 결산 (월말 아님)
    # 12/31 결산을 하는 회사의 3/31 분기, 2023년 전 늦은 날짜는 해당 없음
    samsung = {date(2024, 12, 31): 12, date(2025, 3, 31): 12, date(2025, 6, 30): 12}
    old = {date(2010, 4, 14): 12}
    # 결산배당만 하는 회사가 기준일을 3/31로 옮김 → 결산. 뒤이은 배당이 없으므로
    annual_only = {date(2023, 12, 31): 12, date(2025, 3, 31): 12, date(2026, 3, 31): 12}
    late = dv.late_annual_dates({"P": posco, "S": samsung, "O": old, "A": annual_only})
    # 포스코 2023-03-31(직전 12/31 자료가 없어도)·2025-03-31은 뒤이은 분기배당이 있어 1분기 그대로
    assert late == {("P", date(2025, 2, 28)), ("P", date(2026, 2, 27)),
                    ("A", date(2025, 3, 31)), ("A", date(2026, 3, 31))}


def test_to_dividends_counts_four_per_year_for_moved_year_end():
    items = [item(SAMSUNG, d, "02", amount="500", cash_rate="10") for d in
             ("20240331", "20240630", "20240930", "20250228", "20250331", "20250630", "20250930", "20260227")]
    rows, _ = dv.to_dividends(items, {SAMSUNG: 1}, dv.TradingDays([]))
    by_year = {}
    for r in sorted(rows, key=lambda r: r.record_date):
        by_year.setdefault(r.fiscal_year, []).append(r.dividend_kind)
    assert by_year == {2024: ["QUARTERLY", "INTERIM", "QUARTERLY", "ANNUAL"],
                       2025: ["QUARTERLY", "INTERIM", "QUARTERLY", "ANNUAL"]}


def kinds_by_year(items):
    rows, _ = dv.to_dividends(items, {SAMSUNG: 1}, dv.TradingDays([]))
    out = {}
    for r in sorted(rows, key=lambda r: r.record_date):
        out.setdefault(r.fiscal_year, []).append((r.record_date.isoformat(), r.dividend_kind))
    return out


def cash(*dates):
    return [item(SAMSUNG, d, "02", amount="500", cash_rate="10") for d in dates]


def test_moved_year_end_plus_one_interim_is_annual_and_interim():
    """#192 실측 포스코인터내셔널: 2022까지 12/31 결산, 이후 결산 기준일 이듬해 3/31, 2025부터 8/18 중간배당 1번."""
    got = kinds_by_year(cash("20221231", "20240331", "20250331", "20250818", "20260331", "20260818"))
    assert got == {2022: [("2022-12-31", "ANNUAL")], 2023: [("2024-03-31", "ANNUAL")],
                   2024: [("2025-03-31", "ANNUAL")],
                   2025: [("2025-08-18", "INTERIM"), ("2026-03-31", "ANNUAL")],
                   2026: [("2026-08-18", "INTERIM")]}


def test_moved_year_end_plus_june_interim():
    """#192 실측 롯데쇼핑·동국제강: 3/31(전년 결산) + 6/30 중간."""
    got = kinds_by_year(cash("20231231", "20250331", "20250630"))
    assert got == {2023: [("2023-12-31", "ANNUAL")], 2024: [("2025-03-31", "ANNUAL")],
                   2025: [("2025-06-30", "INTERIM")]}


def test_single_mid_year_dividend_is_interim_and_quarterly_payers_stay_quarterly():
    """#192: SK형(12/31 결산 + 8월 1번)은 중간, KB금융형(5·8·11월 + 이듬해 2~3월 결산)은 분기 그대로.
    진행 중인 해에 1분기만 나와도 전년도가 3번이면 분기."""
    sk = kinds_by_year(cash("20231231", "20240814", "20241231", "20250814"))
    assert sk == {2023: [("2023-12-31", "ANNUAL")], 2024: [("2024-08-14", "INTERIM"), ("2024-12-31", "ANNUAL")],
                  2025: [("2025-08-14", "INTERIM")]}
    kb = kinds_by_year(cash("20250512", "20250811", "20251114", "20260227", "20260508"))
    assert kb == {2025: [("2025-05-12", "QUARTERLY"), ("2025-08-11", "QUARTERLY"), ("2025-11-14", "QUARTERLY"),
                         ("2026-02-27", "ANNUAL")],
                  2026: [("2026-05-08", "QUARTERLY")]}


def test_single_quarterly_before_reform_is_unchanged():
    """2022년 이전은 월로만 판단 (기준일을 옮길 수 없던 때)."""
    got = kinds_by_year(cash("20210930", "20211231"))
    assert got == {2021: [("2021-09-30", "QUARTERLY"), ("2021-12-31", "ANNUAL")]}


def test_ex_dividend_date_moves_back_when_record_date_is_closed():
    # 2024-12-26(목)·27(금)·30(월) 거래, 12-31(화) 연말 휴장, 2025-01-01 신정, 01-02(목) 거래 (#145)
    days = dv.TradingDays([date(2024, 12, 26), date(2024, 12, 27), date(2024, 12, 30), date(2025, 1, 2)])
    assert days.ex_dividend_date(date(2024, 12, 31)) == date(2024, 12, 27)   # 휴장일 기준일: 마지막 결제일 12-30의 전날
    assert days.ex_dividend_date(date(2024, 12, 30)) == date(2024, 12, 27)   # 거래일 기준일: 바로 전 거래일
    assert days.ex_dividend_date(date(2024, 12, 29)) == date(2024, 12, 26)   # 일요일 기준일: 금요일 결제 → 목요일
    assert days.ex_dividend_date(date(2024, 12, 26)) is None                 # 앞에 거래일이 없음
    assert days.ex_dividend_date(date(2025, 1, 3)) is None                   # 달력 밖


# ── 작업 ──────────────────────────────────────────────

def test_handler_maps_rows_and_is_idempotent(pool, clean_tables, redis_client, gokr_settings, monkeypatch):
    fake = FakeDataGoKr(ITEMS)
    monkeypatch.setattr(dv, "client_factory", lambda ctx: make_client(redis_client, gokr_settings, fake))
    assert HANDLERS[dv.JOB_TYPE] is dv.handle
    with pool.connection() as conn:
        seed(conn)
        result = run(conn, redis_client, gokr_settings)
        first = rows(conn)
        again = run(conn, redis_client, gokr_settings)
        assert rows(conn) == first                      # 두 번 돌려도 같다
    assert fake.pages == [1, 2, 3, 1, 2, 3]           # 10건을 4건씩 3페이지
    assert (result.total_count, result.success_count) == (10, 7) and again.success_count == 7
    d = Decimal
    assert first == [
        (SAMSUNG, date(2024, 12, 31), "ANNUAL", "CASH", 2024, date(2024, 12, 27), date(2025, 4, 17), d("361"), d("361"), "DATA_GO_KR"),
        (SAMSUNG, date(2025, 6, 30), "INTERIM", "CASH", 2025, date(2025, 6, 27), date(2025, 8, 20), d("361"), d("361"), "DATA_GO_KR"),
        (SAMSUNG, date(2025, 9, 30), "QUARTERLY", "CASH", 2025, date(2025, 9, 29), None, d("361"), d("361"), "DATA_GO_KR"),
        (SAMSUNG_PREF, date(2024, 12, 31), "ANNUAL", "CASH", 2024, date(2024, 12, 27), None, d("361.5"), d("361.5"), "DATA_GO_KR"),
        (CELLTRION, date(2022, 12, 31), "ANNUAL", "STOCK", 2022, date(2022, 12, 29), date(2023, 4, 10), d("0.005"), d("0.5"), "DATA_GO_KR"),
        (CELLTRION, date(2024, 12, 31), "ANNUAL", "CASH", 2024, date(2024, 12, 27), date(2025, 4, 23), d("750"), d("750"), "DATA_GO_KR"),
        (CELLTRION, date(2024, 12, 31), "ANNUAL", "STOCK", 2024, date(2024, 12, 27), date(2025, 4, 14), d("0.05"), d("5"), "DATA_GO_KR"),
    ]


def test_to_dividends_counts_skipped():
    stocks = {SAMSUNG: 1, SAMSUNG_PREF: 2, CELLTRION: 3}
    out, skipped = dv.to_dividends(ITEMS, stocks, dv.TradingDays([]))
    assert len(out) == 7 and all(r.ex_dividend_date is None for r in out)     # 달력이 비면 배당락일 없음
    assert (skipped.no_dividend, skipped.zero_amount, skipped.zero_rate, skipped.unmatched_rows,
            skipped.unmatched_isins, skipped.invalid) == (1, 1, 1, 1, 1, 0)


def test_kind_change_replaces_old_row_and_keeps_other_sources(pool, clean_tables, redis_client, gokr_settings,
                                                              monkeypatch):
    fake = FakeDataGoKr([item(SAMSUNG, "20250930", "02", amount="361", cash_rate="361")])
    monkeypatch.setattr(dv, "client_factory", lambda ctx: make_client(redis_client, gokr_settings, fake))
    with pool.connection() as conn:
        ids = seed(conn)
        # 옛 규칙(9월 = 분기)으로 들어간 행, 다른 출처 행. 새 규칙(#192): 그해 결산 말고 한 번뿐이면 중간
        for kind, source in (("QUARTERLY", "DATA_GO_KR"), ("ANNUAL", "DART")):
            conn.execute("""INSERT INTO dividend (stock_id, fiscal_year, dividend_kind, dividend_type, record_date,
                                                  dividend_per_share, source)
                            VALUES (%s, 2025, %s, 'CASH', '2025-09-30', 361, %s)""", (ids[SAMSUNG], kind, source))
        conn.commit()
        run(conn, redis_client, gokr_settings)
        got = conn.execute("SELECT dividend_kind, source FROM dividend ORDER BY source").fetchall()
    assert got == [("ANNUAL", "DART"), ("INTERIM", "DATA_GO_KR")]


# ── 클라이언트 ─────────────────────────────────────────

def test_over_limit_xml_defers(redis_client, gokr_settings):
    xml = ("<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
           "<returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</returnAuthMsg>"
           "<returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")
    client = make_client(redis_client, gokr_settings, FakeDataGoKr([], body=xml))
    with pytest.raises(DeferJob) as e:
        client.dividends()
    assert e.value.delay_sec > 0


def test_key_error_xml_is_api_error(redis_client, gokr_settings):
    xml = ("<OpenAPI_ServiceResponse><cmmMsgHeader><returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg>"
           "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")
    client = make_client(redis_client, gokr_settings, FakeDataGoKr([], body=xml))
    with pytest.raises(DataGoKrApiError) as e:
        client.dividends()
    assert e.value.code == "30"


def test_count_mismatch_is_error(redis_client, gokr_settings):
    client = make_client(redis_client, gokr_settings, FakeDataGoKr(ITEMS[:3], total=5))   # 5건이라면서 3건만
    with pytest.raises(DataGoKrApiError, match="받은 3건"):
        client.dividends()


def test_client_requires_key_and_blocks_other_paths(redis_client, settings):
    with pytest.raises(RuntimeError, match="DATA_GO_KR_SERVICE_KEY"):
        DataGoKrClient(redis_client, settings)
    client = DataGoKrClient(redis_client, settings.model_copy(update={"data_go_kr_service_key": SecretStr("k")}),
                            http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))))
    with pytest.raises(ForbiddenEndpointError):
        client.get("/1160100/service/GetStockSecuritiesInfoService/getStockPriceInfo")
    client.close()
