"""finminer 수집기.

출처(공공데이터포털, DART, LS증권, 네이버)에서 데이터를 받아 PostgreSQL에 멱등 upsert한다.
테이블은 만들지 않는다. 스키마의 기준은 api/의 Flyway 마이그레이션이다.
"""
