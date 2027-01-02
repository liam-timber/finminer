"""저녁 수집 (#207). 평일 18:30 KST, 장 마감 뒤. cron 18:00·18:30·20:00·20:40 줄을 대신한다.

    [주식시세, 일봉] → 수정 계수 ─────────────┐
     일봉 → 거래일 달력 → 배당 ────────────────┴→ 수정주가·총수익
     수급, 지수                                  (나란히)
     공시 목록 → 재무제표                         (DART, 예산이 차면 다음 날로 미뤄져 건너뜀)

- 수정 계수는 주식시세(이전상장일 판단, #185)와 일봉(기준가) 뒤, 배당은 달력(배당락일) 뒤,
  수정주가는 수정 계수와 배당 뒤. cron은 이 순서를 시각 짐작(20:40 등)으로 맞췄다
- 주식시세는 하루 이상 늦게 올라오는 출처라 최근 10일을 다시 받는다 (그날 이전상장일은 다음 날 고쳐짐)
- 23:00 VM 종료 전에 끝나게 실행 시간을 제한한다
- DB 백업(20:30)과 로그 정리는 cron에 남는다 (Airflow가 멈춰도 돌아야 해서)
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import dag

from finminer_dags.tasks import KST, collect


@dag(
    dag_id="finminer_evening",
    schedule="30 18 * * 1-5",
    start_date=pendulum.datetime(2027, 1, 1, tz=KST),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=4, minutes=15),   # 18:30 → 22:45
    tags=["finminer", "daily"],
)
def finminer_evening():
    stock_price = collect("datagokr.stock_price", with_date=True, params={"lookback_days": 10})
    daily_price = collect("ls.daily_price", with_date=True, params={"lookback_days": 14})
    investor_flow = collect("ls.investor_flow", with_date=True, params={"lookback_days": 14})
    index_daily = collect("ls.index_daily", with_date=True, params={"lookback_days": 14})
    price_adjustment = collect("ls.price_adjustment", with_date=True, params={"lookback_days": 14})
    calendar = collect("calc.trading_calendar")
    dividend = collect("datagokr.dividend")
    price_adjusted = collect("calc.price_adjusted")
    disclosure = collect("dart.disclosure", with_date=True, params={"lookback_days": 7},
                         timeout_hours=2, skip_on_timeout=True)
    financial = collect("dart.financial", with_date=True, params={"lookback_days": 7},
                        timeout_hours=2, skip_on_timeout=True)

    [stock_price, daily_price] >> price_adjustment
    daily_price >> calendar >> dividend
    [price_adjustment, dividend] >> price_adjusted
    disclosure >> financial
    # investor_flow, index_daily: 나란히, 뒤따르는 작업 없음


finminer_evening()
