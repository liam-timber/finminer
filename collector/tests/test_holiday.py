"""공휴일 (#149): 특일 정보 → public_holiday, 거래일 달력 예상값에 반영."""

from datetime import date

import httpx
import pytest
from pydantic import SecretStr

from finminer_collector import holiday as hd
from finminer_collector import trading_calendar as tc
from finminer_collector.jobqueue import Job, JobContext
from finminer_collector.jobs import HANDLERS
from finminer_collector.ratelimit import RateLimit
from finminer_collector.runs import start_run
from finminer_collector.sources.datagokr import HOLIDAY_PATH, DataGoKrApiError, DataGoKrClient


def item(d, name, holiday="Y"):
    return {"dateKind": "01", "dateName": name, "isHoliday": holiday, "locdate": int(d), "seq": 1}


Y2027 = [item("20270101", "1월1일"), item("20270206", "설날"), item("20270208", "설날"),
         item("20270209", "대체공휴일(설날)"), item("20270505", "어린이날"), item("20270505", "부처님오신날")]


class FakeSpcde:
    def __init__(self, by_year, total=None):
        self.by_year, self.total = by_year, total
        self.calls: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == HOLIDAY_PATH
        q = dict(request.url.params)
        assert q["ServiceKey"] == "test-key" and q["_type"] == "json"   # 옛 서비스 형식
        self.calls.append(q)
        items = self.by_year.get(int(q["solYear"]), [])
        body_items = {"item": items[0] if len(items) == 1 else items} if items else ""   # 1건이면 객체, 0건이면 빈 문자열
        return httpx.Response(200, json={"response": {
            "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
            "body": {"items": body_items, "numOfRows": 100, "pageNo": 1,
                     "totalCount": self.total if self.total is not None else len(items)}}})


@pytest.fixture()
def gokr_settings(settings):
    return settings.model_copy(update={"data_go_kr_service_key": SecretStr("test-key")})


def make_client(redis_client, gokr_settings, fake) -> DataGoKrClient:
    http = httpx.Client(base_url="https://apis.data.go.kr", transport=httpx.MockTransport(fake.handler))
    client = DataGoKrClient(redis_client, gokr_settings, http=http, sleep=lambda s: None)
    client._bucket._limit = RateLimit(capacity=1000, refill_per_sec=1000)
    return client


@pytest.fixture()
def clean_tables(pool):
    yield
    with pool.connection() as conn:
        conn.execute("TRUNCATE public_holiday")


def run(conn, redis_client, gokr_settings, params):
    job = Job(type=hd.JOB_TYPE, params=params)
    run_id = start_run(conn, job.type, None, job.params)
    conn.commit()
    return hd.handle(JobContext(conn, run_id, job, redis_client, gokr_settings), params)


def stored(conn):
    return conn.execute("SELECT holiday_date, name, is_holiday, source FROM public_holiday ORDER BY 1, 2").fetchall()


def test_handler_saves_years_and_syncs_removed(pool, clean_tables, redis_client, gokr_settings, monkeypatch):
    fake = FakeSpcde({2027: Y2027, 2028: [item("20280101", "1월1일")]})
    monkeypatch.setattr(hd, "client_factory", lambda ctx: make_client(redis_client, gokr_settings, fake))
    assert HANDLERS[hd.JOB_TYPE] is hd.handle
    with pool.connection() as conn:
        result = run(conn, redis_client, gokr_settings, {"years": [2027, 2028]})
        first = stored(conn)
        run(conn, redis_client, gokr_settings, {"years": [2027, 2028]})
        assert stored(conn) == first                                    # 멱등
        fake.by_year[2027] = [x for x in Y2027 if x["dateName"] != "대체공휴일(설날)"]   # 출처에서 빠짐
        fake.by_year[2028] = []                                         # 비어 오면 있던 행을 지우지 않음
        run(conn, redis_client, gokr_settings, {"years": [2027, 2028]})
        after = stored(conn)
    assert result.total_count == 7 and len(first) == 7
    assert (date(2027, 5, 5), "부처님오신날", True, "DATA_GO_KR") in first   # 같은 날 둘 다
    assert [r[1] for r in after if r[0] == date(2027, 2, 9)] == []
    assert (date(2028, 1, 1), "1월1일", True, "DATA_GO_KR") in after
    assert [c["solYear"] for c in fake.calls] == ["2027", "2028"] * 3   # 연도마다 1번


def test_count_mismatch_is_error(redis_client, gokr_settings):
    client = make_client(redis_client, gokr_settings, FakeSpcde({2027: Y2027}, total=30))
    with pytest.raises(DataGoKrApiError, match="2027년 받은 6건"):
        client.holidays(2027)


# ── 달력 예상값 ─────────────────────────────────────────

def test_build_future_uses_holidays_and_labor_day():
    holidays = {date(2027, 2, 8): "설날", date(2027, 2, 9): "대체공휴일(설날)", date(2027, 5, 5): "부처님오신날·어린이날"}
    days = {d.trade_date: d for d in tc.build({date(2026, 12, 24)}, date(2026, 12, 24), date(2026, 12, 24),
                                              date(2027, 5, 10), holidays)}
    assert days[date(2027, 2, 8)] == tc.Day(date(2027, 2, 8), False, "예상·설날")
    assert days[date(2027, 2, 9)] == tc.Day(date(2027, 2, 9), False, "예상·대체공휴일(설날)")
    assert days[date(2027, 2, 10)].is_open
    assert days[date(2027, 5, 1)] == tc.Day(date(2027, 5, 1), False, "예상·주말")      # 2027-05-01은 토요일
    assert days[date(2027, 5, 5)].note == "예상·부처님오신날·어린이날"


def test_labor_day_is_fixed_krx_holiday():
    assert tc.fixed_holiday(date(2028, 5, 1)) == "근로자의날"                          # 월요일
    days = {d.trade_date: d for d in tc.build({date(2026, 12, 24)}, date(2026, 12, 24), date(2026, 12, 24),
                                              date(2028, 5, 2))}
    assert days[date(2028, 5, 1)] == tc.Day(date(2028, 5, 1), False, "예상·근로자의날")


def test_holidays_do_not_change_past(pool, clean_tables):
    # 과거는 일봉 기준: 공휴일 표에 있어도 일봉이 있으면 거래일
    days = {d.trade_date: d for d in tc.build({date(2026, 12, 23), date(2026, 12, 24)}, date(2026, 12, 23),
                                              date(2026, 12, 24), date(2026, 12, 24), {date(2026, 12, 24): "가짜"})}
    assert days[date(2026, 12, 24)].is_open


def test_load_holidays_joins_same_day_names(pool, clean_tables):
    with pool.connection() as conn:
        hd.save_year(conn, 2027, hd.to_holidays(Y2027 + [item("20270301", "기념일", holiday="N")]))
        got = tc.load_holidays(conn)
    assert got[date(2027, 5, 5)] == "부처님오신날·어린이날" and date(2027, 3, 1) not in got   # 휴일 아님은 빼고
