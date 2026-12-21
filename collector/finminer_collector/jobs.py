"""작업 종류 → 핸들러 등록.

실제 수집 작업은 각 이슈에서 추가한다: 거래일 캘린더(#12), 종목 마스터(#13), 일봉(#14), DART(#16·#17) ...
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
