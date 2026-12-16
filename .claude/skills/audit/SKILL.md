---
name: audit
description: 코드·스키마·데이터 설계를 CLAUDE.md 규칙과 금융 데이터 정확성 기준으로 점검하고 보고서를 낸다. 수정은 하지 않는다. "점검해줘", "감사", "규칙 위반 없나" 요청에 사용.
---

# 감사 (읽기 전용)

수정하지 않고 발견 사항만 보고한다.

## 점검 항목
1. **CLAUDE.md 규칙 위반**
   - MySQL `ENUM` 사용, `@Enumerated(ORDINAL)`, `EAGER` 연관관계, `@ManyToMany`
   - 이미 커밋된 Flyway 파일의 변경 (`git log -p -- api/src/main/resources/db/migration/`)
   - Python 쪽 테이블 자동 생성 코드
2. **세 곳의 일치 여부:** ERD(`docs/erd/erd.dbml`) ↔ Flyway SQL ↔ JPA 엔티티 ↔ Python enum
3. **데이터 정확성 위험**
   - 생존자 편향: 폐지 종목을 거르거나 삭제하는 코드
   - 미래참조 편향: 재무·배당 조회에 `available_date` 기준이 빠진 곳
   - 수정주가: 원천 테이블에 수정 가격을 덮어쓰는 코드
   - 멱등성: upsert가 아닌 단순 insert
4. **보안:** 비밀 값 하드코딩, `.env` 커밋, 로그에 키 출력

## 보고 형식
| 심각도 | 위치 (파일:줄) | 문제 | 근거 규칙 | 제안 |
|---|---|---|---|---|

심각도: 높음(데이터 오염·보안), 중간(규칙 위반), 낮음(개선 제안). 문제가 없으면 "발견 없음"과 점검한 범위를 적는다.
