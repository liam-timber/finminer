---
name: ddl-extract
description: ERD(docs/erd/erd.dbml)에서 지정한 테이블을 MySQL DDL로 추출해 새 Flyway 마이그레이션 파일을 만든다. "V1 만들어줘", "이 테이블 마이그레이션 추가" 요청에 사용.
---

# ERD → Flyway DDL

## 절차
1. 대상 테이블을 확인한다. 지정이 없으면 묻는다 (로드맵 단계별로 나눠 만드는 것이 원칙).
2. 다음 버전 번호를 정한다: `api/src/main/resources/db/migration/`의 가장 큰 `V{n}` + 1. **기존 파일은 절대 수정하지 않는다.**
3. DBML을 MySQL DDL로 옮긴다. 변환 규칙:
   - DBML `Enum` 타입 → `VARCHAR(n)` + `CONSTRAINT chk_<table>_<col> CHECK (col IN (...))`. MySQL `ENUM` 금지.
   - `boolean` → `TINYINT(1)` (또는 `BOOLEAN`), `datetime` → `DATETIME`, `json` → `JSON`
   - 복합 PK·unique·index는 DBML `indexes` 블록 그대로
   - FK: 기준 테이블은 `FOREIGN KEY`를 건다. 대용량 시계열(`daily_*`, `minute_price`, `financial_item`)은 FK 없이 인덱스만.
   - 테이블 옵션: `ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci`
   - 참조 순서: 참조되는 테이블을 먼저 만든다.
4. 파일명 `V{n}__{영문_설명}.sql` (밑줄 두 개).
5. 검증: Docker가 켜져 있으면 `cd api && ./gradlew bootRun`으로 Flyway 적용을 확인하고, 아니면 검증하지 못했다고 보고한다.
6. 엔티티가 이미 있으면 `ddl-auto=validate`와 맞는지 확인할 항목을 알려준다.

## 참고
- Node가 있으면 `npx @dbml/cli dbml2sql --mysql docs/erd/erd.dbml`로 초안을 뽑을 수 있다. 단 ENUM이 그대로 나오므로 위 규칙대로 고쳐야 한다.
