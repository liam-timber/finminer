# finminer

KOSPI·KOSDAQ 전 종목의 시세·재무·배당 데이터와 공시, 뉴스, 무역 수출입 데이터, 그리고 해외 주식 시세를 수집하는 **개인용 퀀트 리서치·데이터 플랫폼**입니다.

- **1차 목표:** 종목 정보 서비스 (검색, 종목 상세, 재무, 배당, 차트)
- **확장 목표:** 퀀트 분석과 백테스트 (팩터 계산, 전략 검증)
- 처음부터 백테스트에 쓸 수 있는 정확도(수정주가, point-in-time, 생존자 편향 방지)를 기준으로 데이터를 쌓습니다.

## 데이터 출처

출처를 늘리지 않고 **데이터를 가장 효율적으로 주는 곳 하나**에서 받습니다. 출처가 늘수록 어댑터·키·약관 검토가 늘고 출처 간 값 차이로 시계열이 섞이기 때문입니다.

| 출처 | 데이터 | 선택 이유 |
|---|---|---|
| **공공데이터포털 (금융위원회)** | 지수, 일봉·상장 정보 대조 검증 | 기준일 하루치 전 종목을 받을 수 있어 호출이 적음. KRX Open API 종료(2027-01-29) 후 KRX가 안내한 공식 대체 경로 |
| **Open DART** | 공시, 재무제표, 배당 | 공시·재무의 유일한 원천. 배당결정 공시에 기준일·주당 배당금·지급일이 있고 배당락일은 거래일 달력으로 계산 |
| **LS증권 Open API** | **종목 마스터(t9945), 일봉(t8410, 원주가·KRX 기준), 투자자별 매매(t1717)**, 이후 실시간 체결·VI·1분봉 | 국내 시세를 한 곳으로 통일. 증권사 시세는 본인 사용 전제라 공개 서비스 시 재배포 약관 재검토 |
| **한국투자증권 (KIS Developers)** | **해외 주식** 시세 (미국 등) | 해외 주식 시세를 Open API로 제공. 해외는 KIS 한 곳으로 통일 |
| **네이버 검색 API** | 뉴스 (제목·링크·요약·발행 시각) | 공식 검색 API. 본문은 저장하지 않음 |
| 무역 수출입 | 미정 | [#9](https://github.com/liam-timber/finminer/issues/9)에서 확정 |

### 수집 방침

- **출처별 어댑터:** 출처마다 인증·토큰·연속조회·에러 형식이 다르므로, 데이터 종류별 공통 인터페이스 뒤에 출처별 구현을 둡니다. 어댑터가 변환까지 끝낸 공통 형식으로 넘깁니다.
- **호출 제한:** 출처·앱키 단위 토큰 버킷을 Redis에 두고, 워커 수와 관계없이 한도를 지킵니다.
- **한 시계열은 한 출처로:** 보조 출처로 자동 전환하지 않습니다. 실패하면 같은 출처로 재시도합니다. 다른 출처 값은 채우는 데 쓰지 않고 검증용 표본 대조에만 씁니다. 모든 행에 `source`를 기록합니다.
- **멱등성:** 모든 저장은 upsert. 같은 작업을 다시 실행해도 중복이 생기지 않습니다.
- **큐 분리:** 매일 수집과 백필(과거 데이터 적재)은 큐를 나눠, 백필이 매일 수집을 밀어내지 않게 합니다.

### 이용 약관 주의

- 증권사 Open API는 계좌 보유자 본인의 이용을 전제로 합니다. 받은 시세를 **다른 사용자에게 제공(재배포)하면 약관 위반**이 될 수 있습니다.
- 거래소 시세를 외부에 제공하려면 KRX 시세정보 이용 계약이 필요합니다.
- 공공데이터포털 금융위원회 데이터(주식시세정보, 지수시세정보, KRX상장종목정보)는 **공공누리 1유형(출처 표시)** 입니다. 화면·문서에 "출처: 금융위원회, 공공데이터포털"을 표시합니다. 데이터는 기준일 다음 영업일 오후 1시 이후 갱신됩니다.
- DART 데이터는 조건(출처 표시 등)을 지키면 비교적 자유롭게 활용할 수 있습니다.
- 네이버 검색 API는 결과의 저장·표시 조건을 따르고, 기사 본문은 저작권 때문에 저장하지 않습니다.
- 이 프로젝트는 **개인 사용**으로 시작합니다. 공개 서비스로 전환할 때는 출처를 라이선스 데이터로 교체합니다 (어댑터 구조로 대비).

## 아키텍처

<p align="center"><img src="docs/images/architecture.svg" alt="finminer 아키텍처: 외부 데이터 → 수집 → 저장 → 제공 → 사용" width="100%"></p>

| 층 | 위치 | 역할 |
|---|---|---|
| 외부 데이터 | | 공공데이터포털(금융위원회), Open DART, LS증권 Open API, 네이버 검색 API, 무역 통계 (출처 확정 예정) |
| 수집 | `collector/` | 출처별 어댑터, 스케줄러, 작업 큐 워커, 실시간 구독 관리 |
| 저장 | `compose.yaml` | PostgreSQL: 확정 데이터 / Redis: 작업 큐, 호출 제한, 토큰, 현재가·당일 봉 |
| 제공 | `api/` | 서비스 API, 관리 API, 실시간 전달 (SSE · WebSocket), MCP 서버 (예정) |
| 사용 | `finminer-web` (별도 저장소), `research/`, `agent/` | 종목 정보 화면·백오피스, 분석·백테스트, AI 에이전트 (예정) |

- 수집과 제공은 서로 직접 호출하지 않고 **저장(PostgreSQL · Redis)을 통해서만** 만납니다.
- 테이블 구조는 `api/`의 **Flyway만** 바꿉니다. 수집기와 분석 코드는 데이터를 읽고 쓰기만 합니다.
- `research/`는 PostgreSQL을 읽기 전용으로 직접 읽습니다 (대량 시계열 조회).
- 점선 상자(MCP 서버, AI 에이전트)는 예정입니다. LLM은 MCP로 정해진 조회 도구만 불러 데이터를 읽습니다.
- 작업 큐는 Redis Streams로 시작합니다. Kafka는 VI·실시간 수집 때 이벤트 기록용으로 도입합니다 (Redis: 지금 상태·작업 지시 / Kafka: 일어난 일의 기록, 다시 읽어 재계산).

## 데이터 설계 원칙

ERD: [docs/erd/erd.dbml](docs/erd/erd.dbml) (dbdiagram.io 또는 VS Code dbdiagram 확장으로 보기)

1. **원천과 파생 분리**
   - 원천: 받은 값 그대로 (원주가, DART 재무 원본, 공시, 기업 이벤트)
   - 파생: 원천에서 다시 계산할 수 있는 값 (수정주가, 배당 재투자 총수익 지수, 표준화 재무)
   - 계산 로직이 바뀌면 파생만 다시 만들고, 원천은 다시 수집하지 않습니다.
2. **Point-in-time:** 그 시점에 시장이 알 수 있었던 값을 재현합니다.
   - 공시마다 `available_date`(공시 다음 거래일)를 두고, 재무·배당·이벤트 조회의 기준으로 씁니다.
   - 정정공시는 덮어쓰지 않고 버전으로 쌓습니다. 서비스는 최신본(`is_latest`), 백테스트는 당시 버전을 씁니다.
3. **생존자 편향 방지:** 상장폐지 종목도 백필에 포함하고 삭제하지 않습니다.
4. **시세 저장 단위**
   - 일봉: `daily_price`가 정답 (장 마감 후 공식 데이터)
   - 분봉: 1분봉만 저장하고 5·10·15·60·120분봉은 1분봉에서 계산
   - 틱: DB에 저장하지 않음 (필요하면 Parquet 파일로 보관)
5. **회사와 종목 분리:** 재무는 회사(`company`)에, 시세·배당은 종목(`stock`)에 붙습니다 (보통주·우선주).

## 기술 스택

| 구분 | 사용 기술 | 상태 |
|---|---|---|
| API 서버 | Kotlin 2.3 (JVM 21), Spring Boot 4.1 (Web MVC, Data JPA, Validation, Actuator) | 구성됨 |
| 데이터베이스 | PostgreSQL 17 (Docker) | 구성됨 |
| DB 마이그레이션 | Flyway | 구성됨 |
| 빌드 | Gradle (Kotlin DSL) | 구성됨 |
| 테스트 | JUnit 5, Testcontainers (PostgreSQL 17, H2 미사용) | 구성됨 |
| 수집기 | Python 3.14 (uv) | 예정 |
| 큐·캐시 | Redis 8.12 (Docker, AOF, `volatile-lru`, 512MB) | 구성됨 |
| 이벤트 스트리밍 | Kafka | VI·실시간 수집 때 도입 |
| 사용자 웹 · 백오피스 | 별도 비공개 저장소 `finminer-web` (프론트 모노레포: `apps/web`, `apps/admin`, `packages/api-client`). 백오피스는 React + TypeScript 계획, 사용자 웹 프레임워크는 첫 화면 때 결정 | 예정 |
| 차트 | TradingView Lightweight Charts | 예정 |
| LLM · 에이전트 | MCP 서버 (데이터 조회 도구), A2A (다중 에이전트, 선택) | 예정 |
| 클라우드 | GCP (서울 리전 asia-northeast3), Compute Engine VM + Docker Compose | 구성됨 |
| 인프라 (IaC) | Pulumi (Python), state는 GCS | 구성됨 |

## 주요 결정

| 결정 | 이유 |
|---|---|
| MySQL → **PostgreSQL** (#57) | 1분봉 같은 대용량 시계열(TimescaleDB 확장: 시간 분할·압축·연속 집계)과 분석 쿼리(병렬 쿼리, 부분 인덱스, BRIN)에 유리. 서비스 조회 성능은 비슷. 데이터·엔티티가 없는 수집 시작 전이라 전환 비용이 가장 낮을 때 결정 |
| **수집은 Python, API는 Kotlin** | 데이터 처리·분석 생태계는 Python, 서비스 API는 Spring |
| **Redis Streams 작업 큐**로 수집, Kafka는 실시간 때 | 호출 제한이 있는 대량 호출을 워커로 분산. Streams는 꺼낸 뒤 워커가 죽어도 미처리 목록에 남아 수집 누락(일봉 구멍)을 막음. Kotlin API도 JSON으로 작업을 넣을 수 있음 |
| **상장폐지 종목 포함** | 빼면 백테스트 수익률이 부풀려짐 (생존자 편향) |
| **정정공시를 버전으로 보관** | 당시 시장이 알던 숫자로 백테스트 (미래참조 편향 방지) |
| **원주가만 저장, 수정주가는 계산** | 출처마다 수정 기준이 달라 원천을 오염시키지 않기 위해 |
| **1분봉만 저장** | 상위 주기 봉은 1분봉에서 정확히 계산 가능. 중복 저장과 불일치 방지 |
| DB `ENUM` 타입 대신 **VARCHAR + CHECK** | 값 추가·삭제가 마이그레이션 한 줄. Kotlin·Python enum과 같은 문자열로 맞춤 |
| **LLM은 MCP 도구로만 데이터 접근** | 테이블 직접 SQL은 숫자 오류·미래참조 위험. 정해진 조회 도구만 열고, 답변의 숫자는 도구 결과에서만 가져오며 기준일·출처를 함께 표시 |
| **MCP 먼저, A2A는 나중** | 챗봇이 데이터를 불러오는 데는 MCP로 충분. A2A는 에이전트가 여러 개로 늘어날 때 도입 |
| **클라우드는 GCP, VM 1대로 시작** | 서울 리전으로 증권사 서버와 지연이 짧음. 개인 규모에서는 관리형 DB(Cloud SQL)·쿠버네티스보다 VM 1대 + Compose가 비용·운영 모두 단순 |
| **인프라는 Pulumi (Python)** | 수집기·분석과 같은 언어로 네트워크·서버를 코드로 관리하고 PR로 검토 |
| **개인 사용으로 시작** | 증권사 API 시세 재배포 제약. 공개 시 라이선스 데이터로 교체 |

## 개발 환경 준비

### 필요한 것

- JDK 21 이상
- Docker Desktop
- uv (Python 모듈 `collector/`, `research/`, `infra/`의 의존성·Python 버전 관리): `brew install uv`
- IDE: IntelliJ IDEA 권장 (Kotlin·Spring). Python·프론트·DBML은 VS Code도 무방
- (선택) DBeaver 등 DB 클라이언트

### 1. 환경 변수

`.env.example`을 `.env`로 복사한 뒤 값을 채웁니다. `.env`는 git에 올라가지 않습니다.

```bash
cp .env.example .env
git config core.hooksPath .githooks   # 커밋 전 검사 훅 사용
```

- pre-commit 훅이 `.env`와 `.env.example`의 **키 이름**을 비교합니다. `.env`에 새 키를 넣고 `.env.example`에 이름을 추가하지 않으면 커밋이 막힙니다. 직접 확인: `scripts/check-env.sh`

- `LS_APP_KEY`, `LS_APP_SECRET`: LS증권 Open API 키
- `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`: `compose.yaml`이 읽어 PostgreSQL 데이터베이스와 앱용 계정을 만듭니다
- `REDIS_PASSWORD`: Redis 비밀번호. 만들기: `printf '\nREDIS_PASSWORD=%s\n' "$(openssl rand -hex 24)" >> .env`. PostgreSQL과 달리 컨테이너를 다시 띄울 때마다 적용됩니다

DB 계정은 볼륨이 처음 만들어질 때만 적용됩니다. 이후 `.env`의 비밀번호를 바꿔도 기존 DB에는 반영되지 않습니다.

### 2. 데이터베이스 실행

Docker Desktop을 켠 뒤 프로젝트 루트에서 실행합니다.

```bash
docker compose up -d
```

데이터는 Docker 볼륨 `finminer_pgdata`에 저장되어 컨테이너를 다시 만들어도 유지됩니다.

### 3. 애플리케이션 실행

```bash
cd api
./gradlew bootRun
```

- Spring Boot가 `compose.yaml`을 읽어 PostgreSQL 컨테이너가 꺼져 있으면 자동으로 띄우고 접속합니다.
- 상태 확인: http://localhost:8080/actuator/health

## 데이터베이스 관리 규칙

- 테이블 생성·변경은 **Flyway 마이그레이션 파일로만** 합니다. 스키마의 기준은 Flyway 하나입니다.
  - Python 수집기는 테이블을 **읽고 쓰기만** 하고, 테이블을 만들거나 바꾸지 않습니다 (ORM 자동 생성 기능 사용 금지).
  - Kotlin과 Python이 같은 테이블을 쓰므로, 컬럼을 바꾸면 양쪽 코드를 함께 수정합니다.
  - 위치: `api/src/main/resources/db/migration/`
  - 파일명: `V1__init.sql`, `V2__add_dividend.sql`처럼 버전 번호를 붙입니다.
  - 이미 적용된 파일은 수정하지 않고, 새 버전 파일을 추가합니다.
- JPA 엔티티와 테이블 구조가 다르면 앱이 시작되지 않습니다 (`ddl-auto=validate`).
- DBeaver에서 테이블 구조를 직접 수정하지 않습니다.
- ERD([docs/erd/erd.dbml](docs/erd/erd.dbml))를 먼저 고치고, 같은 변경을 마이그레이션 파일로 옮깁니다.
- 고정된 값 목록(시장, 보고서 종류 등)은 DB `ENUM` 타입 대신 **`VARCHAR` + `CHECK` 제약 + 코드 enum**으로 관리합니다. JPA는 `@Enumerated(EnumType.STRING)`만 씁니다.
- 수집 데이터는 soft delete(`deleted_at`)를 쓰지 않습니다. 상장폐지 같은 변화는 상태 컬럼(`delisted_date`)으로 표현합니다.

## 배포

**GCP** 서울 리전(asia-northeast3)에 VM 1대를 두고, 로컬과 같은 `compose.yaml`로 PostgreSQL·Redis·API·수집기를 함께 띄웁니다. 인프라는 `infra/`의 **Pulumi (Python)** 코드로 관리합니다. 콘솔로 먼저 만든 리소스는 #40에서 `pulumi import`로 가져왔고, 이후 변경은 코드로만 합니다. 사용법은 [infra/README.md](infra/README.md).

| 구성 | 방향 |
|---|---|
| 서버 | Compute Engine `finminer-dev`: `e2-custom-2-6912` (vCPU 2, 메모리 6.75GB), 표준 VM, asia-northeast3-c, Ubuntu 24.04 LTS |
| 디스크 | pd-balanced 부팅 30GB + 데이터 30GB 분리(`/mnt/data`, Docker 데이터 위치). 사용률 70% 알림, 1분봉 적재 전 증설 |
| 네트워크 | 전용 VPC. 방화벽은 기본 거부, PostgreSQL·Redis 포트는 외부에 열지 않음 (컨테이너 내부 통신만) |
| 접속 | SSH 포트 외부 미개방. IAP TCP 전달(`35.235.240.0/20`만 허용) + OS Login으로만 접속 |
| 외부 호출 | VM에 외부 IP 없음. 증권사·DART·공공데이터포털·네이버 호출은 Cloud NAT의 고정 출구 IP로 나감. 증권사의 IP 등록 요구 여부는 확인 필요 |
| 권한 | VM 전용 서비스 계정에 필요한 권한만 부여 (기본 Compute 서비스 계정의 Editor 권한 사용 안 함) |
| 백업 | 평일 `pg_dump` → GCS 버킷(30일, VM은 삭제 권한 없음) + 매일 디스크 스냅샷. 실시간 수집 전 WAL 아카이빙 추가 예정 |
| 가동 시간 | 평일 06:00 자동 시작, 매일 23:00 자동 종료 (GCP 인스턴스 일정, #97·#138). 24시간 대비 약 51% |
| 공개 시 | 사용자 웹을 공개할 때 HTTPS 로드밸런서 + Cloud Armor 앞단 추가 |
| 상태 관리 | Pulumi state는 GCS 버킷 (버전 관리) |

- 배포·매일 일정·로그 보는 법: [docs/deploy.md](docs/deploy.md). 서버에서 `scripts/deploy.sh [all|app|api|web|collector|airflow]` 한 번으로 스키마 적용(Flyway)과 대상(수집기·API·웹) 재시작까지 한다.
- 증권사 시세를 클라우드 서버에서 받는 것이 약관상 허용되는지 먼저 확인합니다.
- Billing 예산 알림을 설정해 비용 급증을 막습니다.

## 보안

가장 민감한 자산은 시세 데이터가 아니라 **증권사 API 키**입니다 (계좌 조회·주문 권한이 있을 수 있음). 시세·공시는 공개 정보지만 키가 새면 계좌 사고로 이어집니다. 상세 체크리스트는 [#39](https://github.com/liam-timber/finminer/issues/39).

| 영역 | 원칙 |
|---|---|
| 비밀 값 | 키·비밀번호는 `.env`(git 제외)에만. 배포 후에는 GCP Secret Manager로 옮기고 정기 교체. 로그에 키·토큰을 남기지 않음 |
| 증권사 키 | LS증권 키는 잔고 없는 **수집 전용 계좌**로 발급. 수집기는 조회 TR만 등록하고 주문 API 호출 경로를 두지 않음 |
| 저장소 | Secret scanning·Push protection, Dependabot 사용. `main`은 PR로만 merge, force push 금지. 증권사 API 명세(`tr_cd/`)는 git 제외 |
| 네트워크 | 방화벽 기본 거부, DB·Redis 포트 외부 미개방. 공개 시에도 로드밸런서만 외부에 노출. SSH 미개방(IAP 접속). 수집기 외부 호출은 허용 목록만. 로컬 compose 포트는 `127.0.0.1`에만 |
| 접근 관리 | GCP·GitHub·증권사 계정 MFA. CI는 Workload Identity Federation(OIDC) 임시 자격 증명(서비스 계정 키 파일 금지). 서비스 계정 최소 권한, DB 계정 분리 (수집기 쓰기 / API 읽기 위주 / 분석·에이전트 읽기 전용 / Flyway DDL) |
| 앱 인증 | OAuth2/OIDC 외부 로그인 + Spring Security (비밀번호 직접 저장 안 함). `USER` / `ADMIN` 권한 분리, 관리 API와 백오피스는 VPN 또는 Zero Trust 뒤에만. 관리자 행위는 감사 로그 |
| 애플리케이션 | SQL 파라미터 바인딩만, 외부 텍스트(공시·뉴스) 출력 시 이스케이프, 사용자 입력 URL 서버 요청 금지(SSRF), 호출 수 제한, 의존성 버전 고정 |
| 데이터 무결성 | 모든 행에 출처 기록, 다른 출처와 표본 대조로 검증, 이상값 탐지. 원천은 덮어쓰지 않음 |
| LLM | MCP 도구는 읽기 전용 조회만. 공시·뉴스 원문 속 지시문을 따르지 않음(프롬프트 인젝션). LLM API로 키·개인정보를 보내지 않음 |
| 탐지·대응 | 감사 로그·이상 탐지·알림, 삭제 불가 백업과 복원 테스트. 사고 시 키 폐기 → 접근 차단 → 원인 확인 → 복구 |
| 인프라 코드 | 네트워크·권한은 Pulumi 코드로만 변경해 PR로 검토하고, 정책 코드로 위험 설정(DB 포트 공개, 암호화 미설정)을 배포 전에 차단 |

- 회원 기능이나 공개 서비스를 시작할 때는 개인정보보호법, 유사투자자문업 해당 여부, 시세 재배포 약관을 먼저 검토합니다.
- 보안 문제를 발견하면 공개 이슈 대신 [Security 탭의 Report a vulnerability](https://github.com/liam-timber/finminer/security/advisories/new)로 비공개 제보해 주세요.

## 프로젝트 구조

백엔드 모노레포입니다 (API, 수집기, 분석, 인프라). 프론트엔드(사용자 웹 + 백오피스)는 별도 비공개 저장소 `finminer-web`에 두고, `api/`가 만드는 OpenAPI 명세로 API 클라이언트를 생성해 연결합니다 (#100).

```
finminer/
├── api/                             # API 서버 (Kotlin, Spring Boot)
│   ├── build.gradle.kts, gradlew    # 빌드 (api/ 안에서 실행)
│   └── src/
│       ├── main/
│       │   ├── kotlin/com/finminer/ # 애플리케이션 코드
│       │   └── resources/
│       │       ├── application.properties
│       │       └── db/migration/    # Flyway SQL 파일 (스키마의 기준)
│       └── test/kotlin/com/finminer/
├── collector/                       # 수집기 (Python, uv): 종목 마스터·일봉·수급, 작업 큐 워커
├── research/                        # 분석·백테스트 (Python, uv) — 예정
├── agent/                           # LLM 에이전트 (Python) — 예정, MCP 서버는 api/에 둠
├── infra/                           # 클라우드 인프라 (Pulumi, Python, uv)
├── docs/erd/                        # ERD (DBML, dbdiagram 레이아웃)
├── tr_cd/                           # 증권사 API 명세 자료 (TR 문서)
├── compose.yaml                     # PostgreSQL + Redis, 모든 모듈 공용
├── .env                             # API 키, DB 비밀번호 (git 제외), 모든 모듈 공용
├── CLAUDE.md                        # Claude Code 작업 규칙
└── .claude/                         # Claude Code 설정, 스킬
```

## 면책

본 프로젝트는 **개인 학습 및 포트폴리오 목적**으로 제작되었으며, 데이터 출처는 **공공데이터포털(금융위원회) / Open DART / LS증권 Open API / 한국투자증권 KIS Developers / 네이버 검색 API**입니다. 각 출처의 이용 약관을 따르며, 수집한 데이터를 재배포하지 않습니다.

이 프로젝트의 데이터와 분석 결과는 개인 연구용이며, 투자 권유가 아닙니다. 데이터의 정확성을 보장하지 않으며, 투자 판단과 그 결과의 책임은 본인에게 있습니다.
