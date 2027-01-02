# finminer

KOSPI·KOSDAQ 시세·재무·배당·공시·무역 데이터를 수집하는 개인용 퀀트 리서치·데이터 플랫폼.
1차 목표는 종목 정보 서비스, 확장 목표는 퀀트·백테스트. 상세는 [README.md](README.md), 스키마 설계는 [docs/erd/erd.dbml](docs/erd/erd.dbml).

## 작업 방식

- **답변은 항상 한국어로 한다.** 영어 자료(웹 검색, API 명세, 도구 출력)를 읽은 직후나 긴 작업 끝의 요약·표도 예외 없이 한국어. 코드·명령어·식별자만 원문 그대로.
- 일반 개발자가 아니라 **금융·퀀트·데이터 수집 전문가** 관점으로 판단한다. 데이터 정확성(생존자 편향, 미래참조 편향, 수정주가, 공시 시점)을 개발 편의보다 먼저 본다. 사용자 결정이 이 관점에서 위험하면 근거와 함께 말한다.
- 코드 작성, 커밋, push는 사용자가 요청할 때만 한다.
- 확인하지 못한 외부 사실(API 호출 한도, 약관, 라이브러리 최신 동작)은 단정하지 말고 "확인 필요"로 표시한다.

## Git 작업 규칙

- 원격 저장소: `github.com/liam-timber/finminer`. 이슈와 PR은 `gh` CLI로 다룬다.
- `main`에 직접 커밋하지 않는다. **이슈를 먼저 만들고, 이슈별 브랜치에서 작업한다.**
- 브랜치 이름: `<type>/liam/#<이슈번호>`
  - 예: 새 기능 `feat/liam/#1`, 버그 `fix/liam/#4`, 설정·구조 정리 `chore/liam/#3`, 문서 `docs/liam/#5`
  - 셸에서는 `#` 때문에 따옴표로 감싼다: `git switch -c 'feat/liam/#1'`
- 커밋 메시지: Conventional Commits + 끝에 이슈 번호
  - type: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`, `data`(수집·스키마)
  - 예: `feat: 일봉 수집기 추가 (#1)`
- `main`에는 PR로 합친다. 이슈가 끝났을 때만 PR 본문에 `closes #번호`를 넣고, 진행 중이면 `#번호`로 연결만 한다.
- PR을 올리면 답변에 **무엇을 merge하면 되는지** 명시한다: PR 번호·링크, 브랜치 방향(`<브랜치> → main`), merge 시 닫히는 이슈. 열린 PR이 여러 개면 merge 순서도 적는다.

## 구성

| 영역 | 기술 | 위치 |
|---|---|---|
| API 서버 | Kotlin 2.3, Spring Boot 4.1, JPA, Flyway | `api/` |
| 수집기 | Python 3.14 (uv) | `collector/` |
| 분석·백테스트 (예정) | Python 3.14 (uv) | `research/` |
| 인프라 | Pulumi (Python, uv), state는 GCS | `infra/` |
| DB | PostgreSQL 17 (Docker Compose) | `compose.yaml` |
| 큐·캐시 | Redis 8.12 (Docker Compose) | `compose.yaml` |
| 사용자 웹 · 백오피스 (예정) | 프론트 모노레포 (백오피스는 React + TS) | **별도 비공개 저장소 `liam-timber/finminer-web`** (#100). 서비스·관리 API는 이 저장소의 `api/`에 둔다 |

- 수집기는 Python으로 확정. Kotlin으로 옮기자고 다시 제안하지 않는다.
- **Python 의존성은 uv로 관리한다.** 모듈마다 `pyproject.toml` + `uv.lock`(커밋) + `.python-version`. `requirements.txt`와 `pip install`은 쓰지 않는다. 추가 `uv add`, 설치 `uv sync`, 실행 `uv run`. 가상환경은 `.venv/`(git 제외).
- GCP 리소스는 콘솔에서 만들거나 고치지 않고 `infra/`의 Pulumi 코드로 바꾼다 (`pulumi preview --diff` 결과를 PR에 첨부).
- 작업 큐는 **Redis Streams + JSON 메시지** (List·RQ 아님: Kotlin API도 작업을 넣고, 꺼낸 뒤 워커가 죽어도 미처리 목록에 남아야 함). 캐시 키에는 TTL, 큐에는 TTL 없음(`volatile-lru`가 큐를 지우지 않게).
- 큐는 둘: 매일·예약·재수집은 `job:collect`(우선), 종목별 백필은 `job:backfill`(우선 큐가 비었을 때만, #123). 워커 3개, 한 번에 1개씩 가져오고 처리 중에는 heartbeat.
- Redis 키 접두어: `job:`(작업 큐), `token:`(API 토큰), `rate:`(호출 제한), 실시간 도입 시 `price:`, `bar:`, `sub:`, `ch:`.
- Spring의 compose 자동 연결은 Redis 비밀번호를 넘기지 않아 `ignore` 라벨로 빼고 `spring.data.redis.*`로 접속한다.
- 서버 배포는 [docs/deploy.md](docs/deploy.md): `scripts/deploy.sh [all|app|api|web|collector|airflow]`(pull → Flyway → 대상만 빌드·재시작. `app`·`api`·`web`·`airflow`는 수집기를 건드리지 않아 백필 중에도 배포 가능, `web`은 Flyway도 건너뜀), 수집 예약은 Airflow DAG(`airflow/dags/`: 아침 07:30·저녁 18:30·재수집 21:00, #207, 정리는 [docs/airflow.md](docs/airflow.md))가 작업을 큐에 넣고 끝나기를 기다린다 (Airflow는 예약·순서·감시만, 실행은 Redis 큐 + 워커 그대로). cron에는 로그 정리·DB 백업만 (`deploy/crontab.airflow.example`, 전환 중에는 `deploy/crontab.example`). 새 수집 작업의 예약은 cron이 아니라 DAG에 넣는다. collector·flyway·airflow는 compose profile이 있어야 뜬다 (로컬 bootRun에서 뜨지 않게).
- 컨테이너 안의 DB·Redis 접속 주소(`postgres:5432`, `redis:6379`)만 compose `environment`에서 덮어쓴다 (compose 네트워크 배선이라 .env 규칙의 예외. 127.0.0.1 바인딩처럼).
- 수집기 로그는 서버에서 JSON 한 줄씩 (`LOG_FORMAT=json`). 집계할 값은 `extra={"event": ...}`로 남기고 키는 `log.EXTRA_FIELDS`에 등록한다 (나중에 Loki·Grafana).
- Kafka는 VI·실시간 수집(#15, #24) 때 도입한다. 그 전에는 Redis 작업 큐로 충분하다.
- 프론트엔드 코드는 이 저장소에 두지 않는다 (`finminer-web`). 프론트는 `api/`의 OpenAPI 명세를 보고 연동한다 (springdoc, 첫 API #21·#22와 함께 도입). 응답을 바꾸면 명세가 바뀌고 프론트 클라이언트가 다시 생성된다. 프론트 이슈는 `finminer-web`에 만든다.
- 모바일 앱은 만들지 않는다.
- `compose.yaml`과 `.env`는 저장소 루트에 두고 모든 모듈이 함께 쓴다. `api/`는 `../.env`, `../compose.yaml`을 참조한다.

## 명령어

```bash
cd api                    # Gradle 명령은 api/ 안에서 실행
./gradlew build -x test   # 컴파일 + jar (Docker 불필요)
./gradlew build           # 테스트 포함. Testcontainers가 PostgreSQL 17 컨테이너를 띄우므로 Docker 필요
./gradlew bootRun         # 실행. spring-boot-docker-compose가 PostgreSQL 컨테이너를 자동으로 띄움
```

- 테스트 DB는 Testcontainers(`TestcontainersConfiguration`)로 실제 PostgreSQL 17을 쓴다. H2 등 인메모리 DB로 대체하지 않는다 (CHECK·부분 인덱스·TIMESTAMPTZ 동작이 다름).
- JDK: Amazon Corretto **21.0.13.1 이상** (보안 패치 요구사항). `JAVA_HOME`은 `~/.zshrc`에서 21로 고정됨.
- 비밀 값은 `.env` (git 제외). 환경 변수를 추가·변경·삭제하면 **같은 커밋에서** `.env.example`(이름만)을 고치고, 사용자에게 로컬·서버 `.env`에 넣을 줄을 알려준다 (`env-sync` 스킬).
- `.env`에만 있고 `.env.example`에 없는 키는 git pre-commit 훅(`scripts/check-env.sh`, 키 이름만 비교)이 커밋을 막는다. 설치: `git config core.hooksPath .githooks`

## 데이터베이스 규칙

- 스키마의 기준은 **Flyway 하나** (`api/src/main/resources/db/migration/`, `V{번호}__{설명}.sql`).
  - **이미 적용된 마이그레이션 파일은 절대 수정하지 않는다.** 변경은 새 버전 파일로.
  - **V1은 #77을 마지막으로 고정**했다 (실제 데이터 적재 전 마지막 직접 수정). 이후 모든 스키마 변경은 `V2__...`부터.
  - ERD(`docs/erd/erd.dbml`)를 먼저 고치고 같은 변경을 마이그레이션으로 옮긴다.
- JPA는 `ddl-auto=validate`. 엔티티와 테이블이 다르면 앱이 뜨지 않는다.
- Python 수집기는 테이블을 읽고 쓰기만 한다. ORM의 테이블 자동 생성 금지.
- 고정 값 목록은 DB `ENUM` 타입 금지 → `VARCHAR` + `CHECK` 제약 + 코드 enum. DB의 CHECK 제약이 기준이고 Kotlin·Python enum 값을 거기에 맞춘다.
- 수집 데이터에는 soft delete(`deleted_at`)를 쓰지 않는다. 상태는 컬럼(`delisted_date` 등)으로 표현.
- 모든 저장은 멱등 upsert (재수집해도 중복 없음). PostgreSQL `INSERT ... ON CONFLICT (유니크 키) DO UPDATE`.
- PostgreSQL 타입: 시각은 `TIMESTAMPTZ`, 고정 길이 코드는 `CHAR` 대신 `VARCHAR` + 길이 CHECK, JSON은 `JSONB`, PK는 `GENERATED ALWAYS AS IDENTITY`. `updated_at`은 DB 트리거(`set_updated_at`)가 갱신.
- 대용량 시계열(`daily_*`, `minute_price`, `financial_item`)은 물리 FK 없이 인덱스만. 기준 테이블은 FK 사용.

## 데이터 설계 원칙

- **원천과 파생 분리:** 원천(원주가, DART 원본, 공시, 이벤트)은 받은 그대로. 파생(수정주가, 총수익 지수, 표준화 재무)은 원천에서 다시 계산 가능해야 한다.
- **Point-in-time:** 공시마다 `available_date`(공시 다음 거래일). 정정공시는 덮어쓰지 않고 버전으로 쌓는다. 서비스는 `is_latest`, 백테스트는 `available_date <= 기준일`.
- **생존자 편향 방지:** 상장폐지 종목도 백필에 포함하고 삭제하지 않는다.
- **종목별 하드코딩 금지:** 특정 종목·회사 코드로 예외를 두지 않는다 (예외 목록, `if code == ...`). 데이터 이상은 원천 값으로 판단하는 **규칙**으로 고치고 전 종목에 똑같이 적용한다 (#170 LS 비율을 실제 주가와 대조, #185 날짜별 시장 구분으로 이전상장일, 배당 종류 추정). 문제를 찾은 실측 종목은 테스트 사례로 고정한다. 규칙으로 판단할 수 없으면 고치지 말고 이슈에 한계로 남긴다.
- **회사와 종목 분리:** 재무는 `company`, 시세·배당은 `stock` (보통주·우선주).
- **시세:** 일봉 정답은 `daily_price` (**KRX 기준**, NXT 통합 값 아님, LS t8410은 원주가 `sujung=N`). 주봉·월봉은 저장하지 않고 일봉에서 계산. 분봉은 1분봉만 저장하고 상위 주기는 1분봉에서 계산. 틱은 DB에 넣지 않는다.
- **ETF·ETN·X클래스(상장 공모펀드)는 종목 마스터에서 제외** (t9945 `etfchk=1`, ISIN `KRG`, 이름 끝 `X클래스`). 종목 마스터에는 주식(보통주·우선주·리츠·스팩·인프라 투융자회사)만. 종목명·시장이 바뀌면 덮어쓰기 전에 `stock_history`에 남긴다.
- **Redis vs PostgreSQL:** 잃어도 다시 만들 수 있는 값(현재가, 당일 봉, 토큰, 큐)은 Redis. 확정 데이터와 다시 구할 수 없는 이벤트(VI)는 PostgreSQL.
- **출처:** LS증권(종목 마스터 t9945·일봉 t8410·투자자별 매매 t1717, 이후 실시간·1분봉), 공공데이터포털 금융위원회(지수, 일봉·상장 정보 대조 검증), Open DART(공시·재무·배당, 종목↔회사 매핑), 한국투자증권 KIS(해외 주식), 네이버 검색 API(뉴스). 무역은 #9에서 확정. 보조 출처 자동 전환 없이 실패 시 같은 출처로 재시도. 출처를 새로 늘리자고 제안하기 전에 기존 출처로 되는지 먼저 본다. KRX(Open API 2027-01-29 종료)와 웹 수집(pykrx)은 쓰지 않는다. 모든 행에 `source` 기록.

## Kotlin / JPA 규칙

- `@Enumerated(EnumType.STRING)`만 사용. `ORDINAL` 금지.
- 연관관계는 전부 `LAZY`. 기본은 N 쪽 `@ManyToOne` 단방향, `@OneToMany`는 꼭 필요할 때만.
- N:M은 `@ManyToMany` 대신 연결 엔티티(`@ManyToOne` 두 개 + unique 제약).
- 목록 조회에서 연관 데이터를 쓰면 fetch join 또는 DTO 조회. 응답은 엔티티가 아니라 DTO (`open-in-view=false`).

## 외부 데이터·약관

- 증권사 Open API 시세는 본인 사용 전제. 다른 사용자에게 제공(재배포)하는 기능을 만들 때는 약관 문제를 먼저 짚는다.
- `tr_cd/`는 증권사 API 명세 자료. 저장소를 공개로 바꾸기 전에 제외해야 한다.
