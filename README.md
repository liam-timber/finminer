# finminer

KOSPI·KOSDAQ 전 종목의 시세·재무·배당 데이터와 공시, 뉴스, 무역 수출입 데이터를 수집하고, 검색·차트·배당 정보를 제공하는 주식 정보 서비스입니다.

## 요구사항

| # | 기능 | 내용 | 우선순위 | 상태 |
|---|---|---|---|---|
| 1 | 무역 수출입 데이터 수집 | 무역 수출입 통계 수집 | **최우선** | 미착수 |
| 2 | 종목 데이터 수집 | KOSPI, KOSDAQ 전 종목 데이터 수집 | 높음 | 미착수 |
| 3 | 공시 수집 | DART 공시 수집 | | 미착수 |
| 4 | 뉴스 수집 | 네이버 뉴스 수집 | | 미착수 |
| 5 | 배당 정보 | 배당률, 지급일, 기준일, 배당금, 권리락, 배당락 | | 미착수 |
| 6 | 검색 | 종목 검색 (구현 방식 미정) | | 미착수 |
| 7 | 차트 | 종목별 차트 | | 미착수 |

## 데이터 출처

| 데이터 | 출처 | 비고 |
|---|---|---|
| 무역 수출입 | 미정 | 수집처 선정 필요 |
| 종목 시세·재무·배당 | 증권사 Open API (LS증권, 한국투자증권, 키움증권 등) | 아래 수집 방침 참고 |
| 공시 | DART (금융감독원 전자공시시스템) Open API | |
| 뉴스 | 네이버 뉴스 | |

### 증권사 Open API 수집 방침

- 한 증권사 API에 고정하지 않습니다. LS증권, 한국투자증권, 키움증권 등의 Open API를 비교해서, **필요한 데이터마다 가장 효율적인 API를 골라** 가져옵니다.
- 비교 기준: 제공 데이터 범위, 호출 제한(초당·일일 건수), 연속 조회 방식, 인증 방식, 안정성
- 증권사별 클라이언트는 같은 인터페이스 뒤에 두어, 데이터 종류별로 사용할 API를 교체할 수 있게 합니다.

## 기술 스택

| 구분 | 사용 기술 |
|---|---|
| 언어 | Kotlin 2.3 (JVM 21) |
| 프레임워크 | Spring Boot 4.1 (Web MVC, Data JPA, Validation, Actuator) |
| 데이터베이스 | MySQL 8.4 (Docker) |
| DB 마이그레이션 | Flyway |
| 빌드 | Gradle (Kotlin DSL) |
| 데이터 출처 | 증권사 Open API, DART, 네이버 뉴스, 무역 통계 (위 [데이터 출처](#데이터-출처) 참고) |

## 개발 환경 준비

### 필요한 것

- JDK 21 이상
- Docker Desktop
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

접속 정보는 팀 내부 채널로 공유합니다.

데이터는 Docker 볼륨 `finminer_mysqldata`에 저장되어 컨테이너를 다시 만들어도 유지됩니다.

### 3. 애플리케이션 실행

```bash
./gradlew bootRun
```

- Spring Boot가 `compose.yaml`을 읽어 MySQL 컨테이너가 꺼져 있으면 자동으로 띄우고 접속합니다.
- 상태 확인: http://localhost:8080/actuator/health

## 데이터베이스 관리 규칙

- 테이블 생성·변경은 **Flyway 마이그레이션 파일로만** 합니다.
  - 위치: `src/main/resources/db/migration/`
  - 파일명: `V1__init.sql`, `V2__add_dividend.sql`처럼 버전 번호를 붙입니다.
  - 이미 적용된 파일은 수정하지 않고, 새 버전 파일을 추가합니다.
- JPA 엔티티와 테이블 구조가 다르면 앱이 시작되지 않습니다 (`ddl-auto=validate`).
- DBeaver에서 테이블 구조를 직접 수정하지 않습니다.

## Docker 명령어

| 명령 | 동작 | 데이터 |
|---|---|---|
| `docker compose up -d` | DB 시작 | 유지 |
| `docker compose stop` | DB 정지 | 유지 |
| `docker compose down` | 컨테이너 삭제 | 유지 |
| `docker compose down -v` | 컨테이너와 볼륨 삭제 | **전부 삭제** |
| `docker compose logs -f mysql` | DB 로그 보기 | — |

## 프로젝트 구조

```
finminer/
├── compose.yaml                     # MySQL 컨테이너 정의
├── build.gradle.kts                 # 빌드 설정, 의존성
├── .env                             # API 키 (git 제외)
└── src/
    ├── main/
    │   ├── kotlin/com/finminer/     # 애플리케이션 코드
    │   └── resources/
    │       ├── application.properties
    │       └── db/migration/        # Flyway SQL 파일
    └── test/kotlin/com/finminer/    # 테스트
```
