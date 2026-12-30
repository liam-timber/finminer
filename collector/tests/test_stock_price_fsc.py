"""금융위 주식시세 (#185): 응답 → daily_price_fsc, 날마다 맞추기, 주말·빈 날, 건수 확인."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import stock_price_fsc as sp
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.datagokr import STOCK_PRICE_PATH, DataGoKrApiError, DataGoKrClient


def item(day, code, market, close, name="테스트", volume="1000"):
    return {"basDt": day, "srtnCd": code, "isinCd": f"KR7{code}003", "itmsNm": name, "mrktCtg": market,
            "clpr": str(close), "vs": "-10", "fltRt": "-.29", "mkp": str(close), "hipr": str(close),
            "lopr": str(close), "trqu": volume, "trPrc": "16727730", "lstgStCnt": "11062278", "mrktTotAmt": "38164859100"}


class FakeFsc:
    def __init__(self, by_day, total=None):
        self.by_day, self.total = by_day, total
        self.days: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == STOCK_PRICE_PATH
        q = dict(request.url.params)
        assert q["serviceKey"] == "test-key" and q["resultType"] == "json"
        self.days.append(q["basDt"])
        items = self.by_day.get(q["basDt"], []) if q["pageNo"] == "1" else []
        return httpx.Response(200, json={"response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
            "body": {"items": {"item": items} if items else "", "numOfRows": int(q["numOfRows"]), "pageNo": 1,
                     "totalCount": self.total if self.total is not None else len(items)}}})


@pytest.fixture()
def gokr_settings(settings):
    return settings.model_copy(update={"data_go_kr_service_key": SecretStr("test-key")})


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE daily_price_fsc")


def use(monkeypatch, redis_client, gokr_settings, fake):
    def factory(ctx):
        http = httpx.Client(base_url="https://apis.data.go.kr", transport=httpx.MockTransport(fake.handler))
        client = DataGoKrClient(redis_client, gokr_settings, http=http, sleep=lambda s: None)
        client._bucket._limit = RateLimit(capacity=1000, refill_per_sec=1000)
        return client
    monkeypatch.setattr(sp, "client_factory", factory)


def run(conn, redis_client, gokr_settings, params):
    job = Job(type=sp.JOB_TYPE, params=params)
    run_id = start_run(conn, job.type, None, job.params)
    conn.commit()
    return sp.handle(JobContext(conn, run_id, job, redis_client, gokr_settings), params)


def stored(conn):
    return conn.execute("SELECT trade_date, stock_code, market, close_price FROM daily_price_fsc ORDER BY 1, 2").fetchall()


def test_parse_keeps_values_as_received():
    q = sp.to_quotes([item("20230628", "232830", "KONEX", 7570, "시큐센")])[0]
    assert (q.isin, q.trade_date, q.market, q.close_price, q.change, q.change_rate, q.market_cap) == (
        "KR7232830003", date(2023, 6, 28), "KONEX", 7570, -10, Decimal("-.29"), 38164859100)
    with pytest.raises(ValueError):
        sp.to_quotes([item("20230628", "232830", "K-OTC", 7570)])   # 모르는 시장은 조용히 버리지 않는다


def test_handler_saves_days_skips_weekend_and_syncs(pool, clean_tables, redis_client, gokr_settings, monkeypatch):
    # 2023-06-30(금), 07-01·02 주말, 07-03(월)
    fake = FakeFsc({"20230630": [item("20230630", "232830", "KOSDAQ", 9150), item("20230630", "000001", "KONEX", 100)],
                    "20230703": [item("20230703", "232830", "KOSDAQ", 9000)]})
    use(monkeypatch, redis_client, gokr_settings, fake)
    assert HANDLERS[sp.JOB_TYPE] is sp.handle
    with pool.connection() as conn:
        result = run(conn, redis_client, gokr_settings, {"from": "2023-06-30", "to": "2023-07-03"})
        assert fake.days == ["20230630", "20230703"]
        assert (result.total_count, result.success_count) == (2, 2)
        assert stored(conn) == [(date(2023, 6, 30), "000001", "KONEX", 100), (date(2023, 6, 30), "232830", "KOSDAQ", 9150),
                                (date(2023, 7, 3), "232830", "KOSDAQ", 9000)]
        # 다시 받으니 그날 000001이 없어짐 → 지움. 빈 날(아직 안 올라옴)은 그대로 둔다
        fake.by_day = {"20230630": [item("20230630", "232830", "KOSDAQ", 9150)]}
        run(conn, redis_client, gokr_settings, {"from": "2023-06-30", "to": "2023-07-03"})
        assert stored(conn) == [(date(2023, 6, 30), "232830", "KOSDAQ", 9150), (date(2023, 7, 3), "232830", "KOSDAQ", 9000)]


def test_days_before_source_start_are_not_requested(pool, clean_tables, redis_client, gokr_settings, monkeypatch):
    fake = FakeFsc({})
    use(monkeypatch, redis_client, gokr_settings, fake)
    with pool.connection() as conn:
        run(conn, redis_client, gokr_settings, {"from": "2019-12-30", "to": "2020-01-03"})
    assert fake.days == ["20200102", "20200103"]


def test_count_mismatch_is_an_error(pool, clean_tables, redis_client, gokr_settings, monkeypatch):
    fake = FakeFsc({"20230630": [item("20230630", "232830", "KOSDAQ", 9150)]}, total=2)
    use(monkeypatch, redis_client, gokr_settings, fake)
    with pool.connection() as conn, pytest.raises(DataGoKrApiError):
        run(conn, redis_client, gokr_settings, {"from": "2023-06-30", "to": "2023-06-30"})
