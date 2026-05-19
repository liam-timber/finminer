from datetime import date

from dotenv import load_dotenv

load_dotenv()

from pykrx import stock

TICKER = "005930"  # 삼성전자
today = date.today().strftime("%Y%m%d")

# by_ticker(날짜) → 그날 전 종목 / by_date(시작, 끝, 티커) → 특정 종목
df = stock.get_market_fundamental_by_date(today, today, TICKER)
if df.empty:
    df = stock.get_market_fundamental_by_ticker(today, alternative=True).loc[[TICKER]]

print(df)
