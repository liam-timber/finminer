# collector

Python 수집기 (예정).

- 출처별 어댑터(공공데이터포털, DART, LS증권, 네이버), 스케줄러, Redis 작업 큐 워커
- 테이블은 만들지 않고 읽기·쓰기만 한다. 스키마의 기준은 `api/`의 Flyway 마이그레이션.
- DB 접속 정보는 저장소 루트의 `.env`를 쓴다.
- 의존성은 uv로 관리한다 (`pyproject.toml` + `uv.lock`). 설치 `uv sync`, 추가 `uv add <패키지>`, 실행 `uv run <명령>`.
