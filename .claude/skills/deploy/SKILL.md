---
name: deploy
description: finminer를 배포한다. 배포 대상이 아직 정해지지 않아 현재는 사전 점검(빌드·테스트·버전 확인)만 수행한다.
disable-model-invocation: true
---

# 배포

> 배포 대상(서버, 클라우드, Docker 레지스트리)이 아직 정해지지 않았다. 정해지면 "배포 실행" 섹션을 채운다.

## 1. 사전 점검 (지금 가능한 부분)
1. 작업 트리가 깨끗한지: `git status` (커밋 안 된 변경이 있으면 멈추고 알린다)
2. JDK 버전: `java -version` → Corretto **21.0.13.1 이상**인지 (보안 패치 요구사항)
3. 빌드와 테스트: `cd api && ./gradlew clean build` (테스트는 DB가 필요하므로 Docker Desktop 실행 상태여야 함)
4. 마이그레이션 점검: `api/src/main/resources/db/migration/`에서 이번 배포에 새로 포함되는 파일 목록과 내용 요약
5. 결과를 표로 보고하고, 하나라도 실패하면 멈춘다.

## 2. 배포 실행 (TODO)
- 대상:
- 방법: (예: Docker 이미지 빌드 → 레지스트리 push → 서버에서 교체)
- JDK 고정: 베이스 이미지 태그에 21.0.13.1 이상 패치 버전 명시
- 롤백 방법:

## 3. 배포 후 확인 (TODO)
- `/actuator/health`가 `UP`인지
- Flyway 적용 기록(`flyway_schema_history`)에 새 버전이 성공으로 남았는지

## 주의
- 배포는 사용자 확인 없이 실행하지 않는다.
- `.env`와 비밀 값은 이미지나 로그에 넣지 않는다.
