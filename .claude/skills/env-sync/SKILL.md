---
name: env-sync
description: 환경 변수 키를 .env.example과 맞춘다. 코드·compose·설정에서 환경 변수를 추가·이름 변경·삭제할 때, 또는 사용자가 ".env 바꿨어", ".env.example 맞춰줘"라고 할 때 사용. .env는 읽지 않는다.
---

# .env ↔ .env.example 동기화

## 사전 조건
- `.env`는 읽지 않는다 (`Read(./.env)` deny, 값 출력 금지). 키 존재 여부는 `scripts/check-env.sh`로만 확인한다 (키 이름만 비교).
- git 훅 설치 여부: `git config --get core.hooksPath`가 `.githooks`인지.

## 절차

### A. 코드에서 환경 변수를 추가·변경·삭제할 때 (Claude가 바꾸는 경우)
1. 사용처를 찾는다: `compose.yaml`의 `${...}`, `api/src/main/resources/application.properties`의 `${...}`, `collector/`·`infra/` 설정 클래스.
2. **같은 커밋에서** `.env.example`을 고친다.
   - 키 이름만 넣고 값은 비운다 (`KEY=`). 실제 값·계정 이름·IP·프로젝트 ID 예시는 넣지 않는다.
   - 위에 주석으로 용도와 로컬 기본값 또는 만드는 방법을 적는다 (예: `# 만들기: openssl rand -hex 24`).
   - 이름을 바꿨으면 옛 키를 지우고, 삭제했으면 지운다.
3. 사용자에게 **`.env`에 넣을 줄을 그대로 복사할 수 있게** 알려준다. 로컬과 GCP 서버(`/home/liam/dev/finminer/.env`) 둘 다.
   - 비밀번호·키는 값 대신 만드는 명령을 준다 (`printf '\nKEY=%s\n' "$(openssl rand -hex 24)" >> .env`).
   - 필수 키라면 넣지 않으면 앱·compose가 시작할 때 오류가 난다는 점을 함께 알린다.
4. 사용자가 넣었다고 하면 `scripts/check-env.sh`로 키 이름이 맞는지 확인하고, 실제 동작(bootRun, compose, 워커)으로 검증한다.

### B. 사용자가 .env를 직접 바꿨다고 할 때
1. `scripts/check-env.sh`를 실행한다. 권한 규칙으로 막히면 사용자에게 실행을 부탁한다.
2. "`.env`에만 있는 키"가 나오면 그 키 이름을 `.env.example`에 추가한다 (값 없이). 용도를 모르면 사용자에게 묻는다.
3. 그 키를 코드가 아직 안 쓰면, 쓸 곳이 있는지 또는 지워도 되는지 확인한다.

## 규칙
- `.env` 값은 읽지도, 출력하지도, 커밋·이슈·PR에 넣지도 않는다.
- `.env.example`은 공개 저장소에 올라간다. 예시값에 계정 이름·이메일·IP·프로젝트 ID를 넣지 않는다.
- 접속 정보(host, port, 계정, 비밀번호)는 코드에 기본값을 두지 않고 `.env`에서만 읽는다. 단 compose 바인딩 주소 `127.0.0.1`은 보안 경계라 코드에 고정한다.
- 변경은 이슈·브랜치·PR 규칙(CLAUDE.md)을 따른다.

## 출력
- `.env.example` 변경을 포함한 커밋
- 사용자 안내: 로컬·서버 `.env`에 추가할 줄 (복사 가능한 코드 블록)
- `scripts/check-env.sh` 결과 (키 이름만)
