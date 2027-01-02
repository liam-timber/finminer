"""아침 수집 (#207). 평일 07:30 KST, 장 시작 전. cron 07:30·07:40·07:50 줄을 대신한다.

    종목 마스터 → DART 회사 매핑          (그날 신규 상장 종목이 저녁 수집에 들어가게, 회사 매핑은 종목 마스터 뒤)
    공휴일 → 거래일 달력                  (임시공휴일 대비 매일, 달력은 공휴일을 받은 뒤)
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import dag

from finminer_dags.tasks import KST, collect


@dag(
    dag_id="finminer_morning",
    schedule="30 7 * * 1-5",
    start_date=pendulum.datetime(2027, 1, 1, tz=KST),
    catchup=False,               # VM이 꺼져 놓친 날은 건너뜀 (저녁 수집이 최근 14일을 다시 받는다)
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=3),
    tags=["finminer", "daily"],
)
def finminer_morning():
    stock_master = collect("ls.stock_master", with_date=True)
    dart_company = collect("dart.company")
    holiday = collect("datagokr.holiday")
    calendar = collect("calc.trading_calendar")

    stock_master >> dart_company
    holiday >> calendar


finminer_morning()
