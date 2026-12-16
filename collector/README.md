# collector

Python 수집기 (예정).

- 출처별 어댑터(KRX, DART, 한국투자증권, LS증권), 스케줄러, Redis 작업 큐 워커
- 테이블은 만들지 않고 읽기·쓰기만 한다. 스키마의 기준은 `api/`의 Flyway 마이그레이션.
- DB 접속 정보는 저장소 루트의 `.env`를 쓴다.
