# research

분석·백테스트용 Python 코드와 노트북 (예정).

- DB를 읽기만 한다.
- 백테스트는 point-in-time 데이터(`available_date`)와 상장폐지 종목을 포함한 유니버스를 쓴다.
- 의존성은 uv로 관리한다 (`pyproject.toml` + `uv.lock`). 설치 `uv sync`, 추가 `uv add <패키지>`, 실행 `uv run <명령>`.
