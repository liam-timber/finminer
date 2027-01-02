"""작업 종류 → 핸들러 등록.

실제 수집 작업은 각 이슈에서 추가한다: 종목 마스터(#13, ls.stock_master), 투자자별 순매수(#27, ls.investor_flow), 일봉(#14, ls.daily_price), 기준가·수정주가 계수(#20, ls.price_adjustment), 거래일 캘린더(#12), DART(#16 공시, #17 재무 dart.financial), 배당(#18, datagokr.dividend), 공휴일(#149, datagokr.holiday), 수정주가·총수익 지수(#159, calc.price_adjusted) ...
"""

from .jobqueue import Handler

HANDLERS: dict[str, Handler] = {}


def register(job_type: str):
    def decorator(func: Handler) -> Handler:
        if job_type in HANDLERS:
            raise ValueError(f"이미 등록된 작업 종류: {job_type}")
        HANDLERS[job_type] = func
        return func

    return decorator


# 수집 작업 모듈. import하면 @register로 HANDLERS에 들어간다 (모듈이 위의 register를 쓰므로 맨 아래에 둔다)
from . import investor_flow as _investor_flow  # noqa: E402,F401  투자자별 순매수 (#27)
from . import stock_master as _stock_master  # noqa: E402,F401  종목 마스터 (#13)
from . import daily_price as _daily_price  # noqa: E402,F401  원주가 일봉 (#14)
from . import price_adjustment as _price_adjustment  # noqa: E402,F401  수정주가 계수 (#20)
from . import dart_company as _dart_company  # noqa: E402,F401  DART 회사 마스터·종목 매핑 (#125)
from . import trading_calendar as _trading_calendar  # noqa: E402,F401  거래일 달력 (#12)
from . import dart_disclosure as _dart_disclosure  # noqa: E402,F401  DART 공시 목록 (#16)
from . import dividend as _dividend  # noqa: E402,F401  배당 (#18)
from . import holiday as _holiday  # noqa: E402,F401  공휴일 (#149)
from . import stock_price_fsc as _stock_price_fsc  # noqa: E402,F401  금융위 주식시세 (#185)
from . import index_daily as _index_daily  # noqa: E402,F401  지수 일봉 (#26)
from . import price_adjusted as _price_adjusted  # noqa: E402,F401  수정주가·총수익 지수 (#159)
from . import dart_financial as _dart_financial  # noqa: E402,F401  DART 재무제표 (#17)
from . import retry_failures as _retry_failures  # noqa: E402,F401  실패 재수집 (#84)
