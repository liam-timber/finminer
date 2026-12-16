# finminer

KOSPI·KOSDAQ 전 종목의 시세·재무·배당 데이터와 공시, 뉴스, 무역 수출입 데이터를 수집하는 **개인용 퀀트 리서치·데이터 플랫폼**입니다.

- **1차 목표:** 종목 정보 서비스 (검색, 종목 상세, 재무, 배당, 차트)
- **확장 목표:** 퀀트 분석과 백테스트 (팩터 계산, 전략 검증)
- 처음부터 백테스트에 쓸 수 있는 정확도(수정주가, point-in-time, 생존자 편향 방지)를 기준으로 데이터를 쌓습니다.

## 데이터 출처

한 곳에 고정하지 않고 **데이터마다 가장 효율적인 출처를 주 출처로 정하고, 장애나 호출 제한에 대비해 보조 출처를 둡니다.**

| 데이터 | 주 출처 | 보조 출처 |
|---|---|---|
| 종목 마스터, 상장·폐지 | KRX | 증권사 |
| 일봉 (과거·매일) | KRX | 한국투자증권, LS증권 |
| 1분봉 (장 마감 후 확정) | 한국투자증권 + LS증권 (종목 분할) | 키움증권 |
| 실시간 체결, VI | 한국투자증권 WebSocket + LS증권 WebSocket | 키움증권 |
| 공시, 재무제표, 배당 사항 | DART Open API | — |
| 배당 일정 | 한국투자증권 (예탁원 정보) | 공공데이터포털 (예탁결제원) |
| 투자자별·프로그램매매, 지수 | KRX | 증권사 |
| 무역 수출입 | 미정 (공공데이터포털 관세청 통계 등 검토) | |
| 뉴스 | 네이버 뉴스 | |

### 수집 방침

- **출처별 어댑터:** 출처마다 인증·토큰·연속조회·에러 형식이 다르므로, 데이터 종류별 공통 인터페이스 뒤에 출처별 구현을 둡니다. 어댑터가 변환까지 끝낸 공통 형식으로 넘깁니다.
- **호출 제한:** 출처·앱키 단위 토큰 버킷을 Redis에 두고, 워커 수와 관계없이 한도를 지킵니다.
- **한 시계열은 한 출처로:** 같은 종목의 일봉은 주 출처로만 채우고, 보조 출처는 실패했을 때만 씁니다. 모든 행에 `source`를 기록합니다.
- **멱등성:** 모든 저장은 upsert. 같은 작업을 다시 실행해도 중복이 생기지 않습니다.
- **큐 분리:** 매일 수집과 백필(과거 데이터 적재)은 큐를 나눠, 백필이 매일 수집을 밀어내지 않게 합니다.

### 이용 약관 주의

- 증권사 Open API는 계좌 보유자 본인의 이용을 전제로 합니다. 받은 시세를 **다른 사용자에게 제공(재배포)하면 약관 위반**이 될 수 있습니다.
- 거래소 시세를 외부에 제공하려면 KRX 시세정보 이용 계약이 필요합니다.
- DART와 공공데이터포털 데이터는 조건(출처 표시 등)을 지키면 비교적 자유롭게 활용할 수 있습니다.
- 이 프로젝트는 **개인 사용**으로 시작합니다. 공개 서비스로 전환할 때는 출처를 라이선스 데이터로 교체합니다 (어댑터 구조로 대비).

## 아키텍처

```mermaid
%%{init: {"theme": "base", "themeVariables": {"fontSize": "14px", "lineColor": "#64748b", "clusterBkg": "#f8fafc", "clusterBorder": "#cbd5e1", "titleColor": "#0f172a", "edgeLabelBackground": "#ffffff"}}}%%
flowchart TB
  subgraph SRC["① 외부 데이터"]
    direction LR
    KRX["KRX<br/>종목 · 일봉"]
    DART["DART<br/>공시 · 재무 · 배당"]
    BRK["증권사 Open API<br/>한투 · LS"]
    TRD["무역 통계<br/>출처 확정 예정"]
  end

  subgraph COL["② 수집 · collector/ · Python"]
    direction LR
    SCH["스케줄러"] --> Q[["Redis Streams<br/>작업 큐"]] --> W["워커<br/>출처별 어댑터 · 호출 제한"]
    RT["실시간 구독<br/>체결 · VI"]
  end

  subgraph STORE["③ 저장"]
    direction LR
    DB[("MySQL<br/>확정 데이터")]
    RC[("Redis<br/>현재가 · 당일 봉 · 토큰")]
  end

  subgraph API["④ 제공 · api/ · Spring Boot"]
    direction LR
    SVC["서비스 API<br/>/api/**"]
    ADM["관리 API<br/>/admin/**"]
    PUSH["실시간 전달<br/>SSE · WebSocket"]
  end

  subgraph USE["⑤ 사용"]
    direction LR
    WEB["사용자 웹<br/>web/"]
    BO["백오피스<br/>별도 저장소"]
    RES["분석 · 백테스트<br/>research/"]
  end

  SRC ==>|"REST · WebSocket"| COL
  COL ==>|"멱등 upsert"| STORE
  STORE ==> API
  API ==> USE
  DB -.->|"읽기 전용"| RES

  classDef src   fill:#eef2ff,stroke:#6366f1,color:#1e1b4b
  classDef col   fill:#ecfdf5,stroke:#10b981,color:#064e3b
  classDef store fill:#fffbeb,stroke:#f59e0b,color:#451a03
  classDef api   fill:#eff6ff,stroke:#3b82f6,color:#172554
  classDef use   fill:#fdf2f8,stroke:#ec4899,color:#500724
  class KRX,DART,BRK,TRD src
  class SCH,Q,W,RT col
  class DB,RC store
  class SVC,ADM,PUSH api
  class WEB,BO,RES use
```

위에서 아래로 데이터가 흐릅니다. **수집 → 저장 → 제공**의 세 층이 서로 직접 의존하지 않고 DB와 Redis를 통해서만 만납니다.

| 층 | 구성 요소 | 역할 |
|---|---|---|
| ② 수집 | Python 수집기 | 출처별 어댑터, 스케줄러, 작업 큐 워커, 실시간 구독 관리 |
| ③ 저장 | MySQL | 확정 데이터의 영구 저장 (시세, 재무, 공시, 이벤트, VI) |
| ③ 저장 | Redis | 작업 큐, 호출 제한, API 토큰, 현재가·당일 봉 (잃어도 다시 만들 수 있는 값) |
| ④ 제공 | Spring Boot (`api/`) | 서비스 API (사용자 웹), 관리 API (백오피스), 실시간 전달 |
| 선택 | Kafka | 공시 → 재무·배당·이벤트 후속 수집 같은 이벤트 파이프라인. Redis로 시작하고 필요할 때 도입 |

- 테이블 구조는 `api/`의 **Flyway만** 바꿉니다. 수집기와 분석 코드는 데이터를 읽고 쓰기만 합니다.
- `research/`는 API를 거치지 않고 MySQL을 읽기 전용으로 직접 읽습니다 (대량 시계열 조회).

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
| 데이터베이스 | MySQL 8.4 (Docker) | 구성됨 |
| DB 마이그레이션 | Flyway | 구성됨 |
| 빌드 | Gradle (Kotlin DSL) | 구성됨 |
| 수집기 | Python | 예정 |
| 큐·캐시 | Redis | 예정 |
| 이벤트 스트리밍 | Kafka | 선택 |
| 사용자 웹 | 미정 (`web/`) | 예정 |
| 백오피스 | React + TypeScript (Vite), 별도 저장소 | 예정 |
| 차트 | TradingView Lightweight Charts | 예정 |

## 주요 결정

| 결정 | 이유 |
|---|---|
| PostgreSQL → **MySQL** | 처음 선택 이유였던 ACID는 MySQL(InnoDB)도 동일하게 지원. 마이그레이션·엔티티가 없는 초기라 전환 비용이 없었음 |
| **수집은 Python, API는 Kotlin** | 데이터 처리·분석 생태계는 Python, 서비스 API는 Spring |
| **Redis 작업 큐**로 수집, Kafka는 선택 | 호출 제한이 있는 대량 TR 호출을 워커로 분산. 운영 부담을 줄이고 필요할 때 Kafka 도입 |
| **상장폐지 종목 포함** | 빼면 백테스트 수익률이 부풀려짐 (생존자 편향) |
| **정정공시를 버전으로 보관** | 당시 시장이 알던 숫자로 백테스트 (미래참조 편향 방지) |
| **원주가만 저장, 수정주가는 계산** | 출처마다 수정 기준이 달라 원천을 오염시키지 않기 위해 |
| **1분봉만 저장** | 상위 주기 봉은 1분봉에서 정확히 계산 가능. 중복 저장과 불일치 방지 |
| MySQL `ENUM` 대신 **VARCHAR + CHECK** | 값 추가·순서 변경 시 대형 테이블 재작성 방지 |
| **개인 사용으로 시작** | 증권사 API 시세 재배포 제약. 공개 시 라이선스 데이터로 교체 |

## 개발 환경 준비

### 필요한 것

- JDK 21 이상
- Docker Desktop
- IDE: IntelliJ IDEA 권장 (Kotlin·Spring). Python·프론트·DBML은 VS Code도 무방
- (선택) DBeaver 등 DB 클라이언트

### 1. 환경 변수

`.env.example`을 `.env`로 복사한 뒤 API 키와 DB 비밀번호를 채웁니다. `.env`는 git에 올라가지 않습니다.

```bash
cp .env.example .env
```

- `LS_APP_KEY`, `LS_APP_SECRET`: LS증권 Open API 키
- `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD`: `compose.yaml`이 읽어 MySQL 데이터베이스와 앱용 계정을 만듭니다
- `MYSQL_ROOT_PASSWORD`: MySQL root 계정 비밀번호 (앱은 사용하지 않음)

DB 계정은 볼륨이 처음 만들어질 때만 적용됩니다. 이후 `.env`의 비밀번호를 바꿔도 기존 DB에는 반영되지 않습니다.

### 2. 데이터베이스 실행

Docker Desktop을 켠 뒤 프로젝트 루트에서 실행합니다.

```bash
docker compose up -d
```

데이터는 Docker 볼륨 `finminer_mysqldata`에 저장되어 컨테이너를 다시 만들어도 유지됩니다.

### 3. 애플리케이션 실행

```bash
cd api
./gradlew bootRun
```

- Spring Boot가 `compose.yaml`을 읽어 MySQL 컨테이너가 꺼져 있으면 자동으로 띄우고 접속합니다.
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
- 고정된 값 목록(시장, 보고서 종류 등)은 MySQL `ENUM` 대신 **`VARCHAR` + `CHECK` 제약 + 코드 enum**으로 관리합니다. JPA는 `@Enumerated(EnumType.STRING)`만 씁니다.
- 수집 데이터는 soft delete(`deleted_at`)를 쓰지 않습니다. 상장폐지 같은 변화는 상태 컬럼(`delisted_date`)으로 표현합니다.

## 프로젝트 구조

모노레포입니다. 사용자용 서비스는 이 저장소에, 관리자용 백오피스는 별도 저장소에 둡니다.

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
├── collector/                       # 수집기 (Python) — 예정
├── research/                        # 분석·백테스트 (Python) — 예정
├── web/                             # 사용자 웹 — 예정
├── docs/erd/                        # ERD (DBML, dbdiagram 레이아웃)
├── tr_cd/                           # 증권사 API 명세 자료 (TR 문서)
├── compose.yaml                     # MySQL (+ Redis 예정), 모든 모듈 공용
├── .env                             # API 키, DB 비밀번호 (git 제외), 모든 모듈 공용
├── CLAUDE.md                        # Claude Code 작업 규칙
└── .claude/                         # Claude Code 설정, 스킬
```

## 면책

이 프로젝트의 데이터와 분석 결과는 개인 연구용이며, 투자 권유가 아닙니다. 데이터의 정확성을 보장하지 않으며, 투자 판단과 그 결과의 책임은 본인에게 있습니다.
