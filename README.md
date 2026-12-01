# finminer

KOSPI·KOSDAQ 전 종목의 시세·재무·배당 데이터와 공시, 뉴스, 무역 수출입 데이터를 수집하는 **개인용 퀀트 리서치·데이터 플랫폼**입니다.

- **1차 목표:** 종목 정보 서비스 (검색, 종목 상세, 재무, 배당, 차트)
- **확장 목표:** 퀀트 분석과 백테스트 (팩터 계산, 전략 검증)
- 처음부터 백테스트에 쓸 수 있는 정확도(수정주가, point-in-time, 생존자 편향 방지)를 기준으로 데이터를 쌓습니다.

## 요구사항

`단계`는 아래 [로드맵](#로드맵)의 단계입니다.

| # | 기능 | 내용 | 단계 | 상태 |
|---|---|---|---|---|
| 1 | 무역 수출입 데이터 수집 | 무역 수출입 통계 수집 (**최우선**, 출처 확정 필요) | 1 | 미착수 |
| 2 | 종목 데이터 수집 | KOSPI, KOSDAQ 전 종목 (상장폐지 종목 포함) 시세 수집 | 1 | 미착수 |
| 3 | 공시 수집 | DART 공시 수집, 공시 종류별 후속 수집(재무·배당·기업 이벤트) 연결 | 1 | 미착수 |
| 4 | 재무 수집 | DART 재무제표 (2015년~), 정정공시 버전 보관 | 1 | 미착수 |
| 5 | 배당 정보 | 배당금, 시가배당률, 기준일, 배당락일, 지급일 | 1 | 미착수 |
| 6 | 기업 이벤트 | 액면분할·병합, 유무상증자(권리락), 감자, 합병 → 수정주가 계산 | 1–2 | 미착수 |
| 7 | 검색 | 종목 검색 (한글 부분 검색) | 2 | 미착수 |
| 8 | 차트 | 일봉(수정주가), 분봉(1·5·10·15·60·120분), 지수 | 2–3 | 미착수 |
| 9 | 백오피스 (웹) | 수집 현황·실패 재수집, 계정 매핑 관리, 데이터 품질 검증 | 2 | 미착수 |
| 10 | 실시간 | 현재가, 장중 분봉 (VI 발동 이력은 1단계부터 수집) | 3 | 미착수 |
| 11 | 수급 | 투자자별 매매동향, 프로그램매매 | 3 | 미착수 |
| 12 | 모바일 앱 | Android·iOS | 3 | 미착수 |
| 13 | 뉴스 수집 | 네이버 뉴스 (제목·링크 중심) | 3 | 미착수 |
| 14 | 퀀트 | 표준화 재무(PIT), 팩터 계산, 백테스트 | 4 | 미착수 |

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

```
[수집 · Python]                         [저장]                  [API · Spring Boot]       [클라이언트]
KRX / DART / 증권사 REST ─┐
                          ├→ Redis 작업 큐 → 워커 ─→ MySQL ─────→ 서비스 API ──────────→ 모바일 앱 (Android·iOS)
증권사 WebSocket ─────────┘        │                   ↑            관리 API ────────────→ 웹 백오피스
                                   └→ Redis (현재가, 당일 봉) ──────→ 실시간 전달 (WebSocket/SSE)
```

| 구성 요소 | 역할 |
|---|---|
| Python 수집기 | 출처별 어댑터, 스케줄러, 작업 큐 워커, 실시간 구독 관리 |
| Redis | 작업 큐, 호출 제한, API 토큰, 현재가·호가·당일 봉 (잃어도 다시 만들 수 있는 값) |
| MySQL | 확정된 데이터의 영구 저장 (시세, 재무, 공시, 이벤트) |
| Spring Boot | 서비스 API (앱), 관리 API (백오피스), 실시간 전달 |
| Kafka (선택) | 공시 → 재무·배당·이벤트 수집 같은 도메인 이벤트 파이프라인. Redis로 시작하고 필요할 때 도입 |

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
| 웹 백오피스 | React + TypeScript (Vite) | 예정 |
| 모바일 앱 | React Native (Expo) 검토 중 | 예정 |
| 차트 | TradingView Lightweight Charts | 예정 |

## 로드맵

| 단계 | 내용 | 결과물 |
|---|---|---|
| 1 | 무역 수출입, 종목 마스터, 거래일 캘린더, 일봉, 공시, 재무, 배당 수집 + 백필. Redis 작업 큐와 수집 이력. **VI 이벤트 수집 시작** | SQL로 종목 분석이 가능한 DB |
| 2 | 서비스 API, 종목 검색, 수정주가 계산, 일봉 차트, 백오피스 | 종목 정보 화면 |
| 3 | 실시간 구독(우량주 고정 + 거래대금 상위 + 조회 종목), 분봉 차트, 수급, 뉴스, 모바일 앱 | 장중 모니터링 |
| 4 | 표준화 재무(PIT), 팩터, 백테스트 | 전략 검증 |

VI 이력은 일별 데이터에 남지 않아 나중에 구할 수 없으므로, 실시간 화면보다 먼저 1단계에서 수집을 시작합니다.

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

## 용어

| 용어 | 뜻 |
|---|---|
| 원주가 / 수정주가 | 실제 거래된 가격 / 분할·증자 등을 반영해 과거 가격을 현재 기준으로 맞춘 가격 |
| 권리락 | 증자로 새 주식을 받을 권리가 없어지는 날. 거래소가 기준가를 낮춰 조정함 |
| 배당락 | 배당을 받을 권리가 없어지는 날 (배당 기준일 직전 거래일). 국내 현금배당은 기준가를 조정하지 않음 → 수정주가가 아니라 총수익 지수로 반영 |
| Point-in-time (PIT) | 특정 시점에 실제로 알 수 있었던 데이터만 쓰는 것 |
| 생존자 편향 | 살아남은 종목만으로 분석해 결과가 실제보다 좋게 나오는 왜곡 |
| VI (변동성 완화장치) | 가격이 급변할 때 2분간 단일가 매매로 전환하는 제도 |
| 백필 | 과거 데이터를 한꺼번에 채워 넣는 작업 |
| 멱등성 | 같은 작업을 여러 번 실행해도 결과가 같은 성질 (재수집해도 중복 없음) |

## 코드 예시

설계 원칙을 실제 코드로 옮긴 예시입니다. 아직 구현 전이며, 구현하면서 이 예시를 기준으로 맞춥니다.

### 1. 멱등 저장 (upsert)

같은 (종목, 거래일)을 다시 수집해도 중복 없이 덮어씁니다. MySQL 8.0.19 이상 문법입니다.

```sql
INSERT INTO daily_price
  (stock_id, trade_date, open_price, high_price, low_price, close_price,
   volume, trading_value, market_cap, listed_shares, source, collected_at)
VALUES
  (1, '2026-11-20', 61000, 62000, 60500, 61800,
   12345678, 760000000000, 368000000000000, 5969782550, 'KRX', NOW())
AS new
ON DUPLICATE KEY UPDATE
  open_price    = new.open_price,
  high_price    = new.high_price,
  low_price     = new.low_price,
  close_price   = new.close_price,
  volume        = new.volume,
  trading_value = new.trading_value,
  market_cap    = new.market_cap,
  listed_shares = new.listed_shares,
  source        = new.source,
  collected_at  = new.collected_at;
```

### 2. Point-in-time 재무 조회

```sql
-- 서비스: 최신 정정본 기준 최근 분기
SELECT *
FROM financial_metric
WHERE company_id = :companyId
  AND fs_div = 'CFS'
  AND is_latest = TRUE
ORDER BY fiscal_year DESC, fiscal_quarter DESC
LIMIT 1;

-- 백테스트: :asOf 시점에 시장이 알 수 있었던 최근 분기 (정정 전 버전일 수 있음)
SELECT *
FROM financial_metric
WHERE company_id = :companyId
  AND fs_div = 'CFS'
  AND available_date <= :asOf
ORDER BY fiscal_year DESC, fiscal_quarter DESC, available_date DESC
LIMIT 1;
```

### 3. 생존자 편향 없는 유니버스

```sql
-- :asOf 시점에 상장되어 있던 KOSDAQ 종목 (이후 폐지된 종목 포함)
SELECT s.id, s.stock_code, h.name
FROM stock s
JOIN stock_history h
  ON h.stock_id = s.id
 AND h.valid_from <= :asOf
 AND (h.valid_to IS NULL OR h.valid_to > :asOf)
WHERE s.listed_date <= :asOf
  AND (s.delisted_date IS NULL OR s.delisted_date > :asOf)
  AND h.market = 'KOSDAQ';
```

### 4. 1분봉으로 상위 주기 봉 만들기

`:intervalSec`에 300(5분), 600(10분), 900(15분), 3600(60분), 7200(120분)을 넣습니다. KST 09:00이 UTC 00:00이라 경계가 09:00부터 맞춰집니다.

```sql
SELECT
  bucket                                               AS bar_time,
  MAX(CASE WHEN rn_first = 1 THEN open_price END)      AS open_price,
  MAX(high_price)                                      AS high_price,
  MIN(low_price)                                       AS low_price,
  MAX(CASE WHEN rn_last = 1 THEN close_price END)      AS close_price,
  SUM(volume)                                          AS volume,
  SUM(trading_value)                                   AS trading_value
FROM (
  SELECT
    m.*,
    FROM_UNIXTIME(FLOOR(UNIX_TIMESTAMP(m.bar_time) / :intervalSec) * :intervalSec) AS bucket,
    ROW_NUMBER() OVER (PARTITION BY FLOOR(UNIX_TIMESTAMP(m.bar_time) / :intervalSec) ORDER BY m.bar_time)      AS rn_first,
    ROW_NUMBER() OVER (PARTITION BY FLOOR(UNIX_TIMESTAMP(m.bar_time) / :intervalSec) ORDER BY m.bar_time DESC) AS rn_last
  FROM minute_price m
  WHERE m.stock_id = :stockId
    AND m.bar_time >= :from
    AND m.bar_time <  :to
) t
GROUP BY bucket
ORDER BY bucket;
```

### 5. 수정주가와 총수익 지수 (Python)

```python
import pandas as pd

def build_adjusted(prices: pd.DataFrame, events: pd.DataFrame, dividends: pd.DataFrame) -> pd.DataFrame:
    """
    prices:    trade_date, close_price               (원주가, 날짜 오름차순)
    events:    ex_date, adjust_factor                (분할·증자 등, ex_date 이전 가격에 곱할 계수)
    dividends: ex_dividend_date, dividend_per_share  (현금배당)
    """
    df = prices.sort_values("trade_date").copy()

    # 1) 누적 수정 계수: ex_date 이전 날짜에 계수를 곱해 나간다 (최신일 = 1)
    df["adjust_factor"] = 1.0
    for ex_date, factor in events[["ex_date", "adjust_factor"]].itertuples(index=False):
        df.loc[df["trade_date"] < ex_date, "adjust_factor"] *= factor
    df["adj_close"] = df["close_price"] * df["adjust_factor"]

    # 2) 총수익 지수: 배당락일에 받은 배당을 재투자했다고 가정
    div = dividends.set_index("ex_dividend_date")["dividend_per_share"]
    df["adj_dividend"] = df["trade_date"].map(div).fillna(0.0) * df["adjust_factor"]
    daily_return = (df["adj_close"] + df["adj_dividend"]) / df["adj_close"].shift(1)
    df["total_return_index"] = daily_return.fillna(1.0).cumprod()

    return df
```

### 6. 고정 값 목록 (enum)

DB의 CHECK 제약이 기준이고, Kotlin과 Python enum은 같은 값을 씁니다.

```sql
-- Flyway 마이그레이션
CREATE TABLE stock (
  id         INT AUTO_INCREMENT PRIMARY KEY,
  stock_code CHAR(6)     NOT NULL,
  market     VARCHAR(20) NOT NULL,
  -- ...
  CONSTRAINT chk_stock_market CHECK (market IN ('KOSPI', 'KOSDAQ'))
);
```

```kotlin
// Spring (Kotlin)
enum class Market { KOSPI, KOSDAQ }

@Entity
class Stock(
    @Enumerated(EnumType.STRING)   // ORDINAL 금지: 값을 끼워 넣으면 기존 데이터 의미가 밀림
    @Column(length = 20, nullable = false)
    val market: Market,
)
```

```python
# 수집기 (Python 3.11+)
from enum import StrEnum

class Market(StrEnum):
    KOSPI = "KOSPI"
    KOSDAQ = "KOSDAQ"
```

### 7. 출처별 어댑터와 장애 전환 (Python)

```python
from dataclasses import dataclass
from datetime import date
from typing import Protocol

@dataclass(frozen=True)
class DailyPriceRow:
    stock_code: str
    trade_date: date
    open_price: int
    high_price: int
    low_price: int
    close_price: int
    volume: int
    trading_value: int
    source: str

class DailyPriceSource(Protocol):
    name: str
    def fetch(self, trade_date: date) -> list[DailyPriceRow]: ...

class SourceRouter:
    """주 출처부터 시도하고, 실패하면 다음 출처로 넘어간다."""

    def __init__(self, sources: list[DailyPriceSource]):
        self.sources = sources  # 우선순위 순서 (설정 파일에서 주입)

    def fetch_daily_prices(self, trade_date: date) -> list[DailyPriceRow]:
        errors: list[str] = []
        for source in self.sources:
            try:
                return source.fetch(trade_date)
            except Exception as e:  # 출처별 예외는 어댑터가 공통 예외로 바꿔서 던지게 한다
                errors.append(f"{source.name}: {e}")
        raise RuntimeError(f"모든 출처 실패 ({trade_date}): {errors}")
```

### 8. Redis 작업 큐 (Streams, Python)

List(`LPUSH`/`BRPOP`)는 처리 중 워커가 죽으면 작업이 사라지므로, ack가 있는 Streams를 씁니다.

```python
import redis

r = redis.Redis(decode_responses=True)
STREAM, GROUP = "jobs:daily", "collectors"   # 백필은 jobs:backfill로 분리

# 처음 한 번: 컨슈머 그룹 생성
try:
    r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
except redis.ResponseError:
    pass  # 이미 있음

# 스케줄러: 전 종목 작업 등록
for code in ["005930", "000660", "035420"]:
    r.xadd(STREAM, {"job": "DAILY_PRICE", "stock_code": code, "trade_date": "2026-11-20"})

# 워커: 꺼내서 처리하고, 성공하면 ack
while True:
    for _, messages in r.xreadgroup(GROUP, "worker-1", {STREAM: ">"}, count=10, block=5000) or []:
        for msg_id, job in messages:
            try:
                handle(job)                 # 호출 제한 확인 → API 호출 → MySQL upsert
                r.xack(STREAM, GROUP, msg_id)
            except Exception:
                pass  # ack하지 않으면 대기 목록(PEL)에 남음 → XAUTOCLAIM으로 다시 가져와 재시도, 횟수 초과 시 collection_failure 기록
```

**Redis 키 규칙**

| 키 | 타입 | 내용 |
|---|---|---|
| `jobs:daily`, `jobs:backfill` | Stream | 수집 작업 큐 (매일 / 백필 분리) |
| `ratelimit:{source}:{appkey}` | String / Hash | 출처·앱키별 호출 제한 토큰 버킷 |
| `token:{source}:{appkey}` | String (TTL) | API 접근 토큰 (워커 공용) |
| `quote:{stock_code}` | Hash | 현재가, 등락률, 누적 거래량 |
| `bar:{stock_code}:{interval}` | Sorted Set | 당일 분봉 (score = 봉 시작 시각) |
| `subscriptions` | Set | 실시간 구독 중인 종목 |

Redis 설정: 큐 유실을 막기 위해 `appendonly yes`, `appendfsync everysec`, `maxmemory-policy noeviction`.

### 9. JPA 조회 규칙 (N+1 방지)

```properties
# application.properties: LAZY 접근을 IN 쿼리로 묶어 N+1을 완화
spring.jpa.properties.hibernate.default_batch_fetch_size=100
```

```kotlin
@Entity
class Stock(
    @ManyToOne(fetch = FetchType.LAZY)        // 연관관계는 전부 LAZY
    @JoinColumn(name = "company_id", nullable = false)
    val company: Company,
)

interface StockRepository : JpaRepository<Stock, Int> {
    // 목록에서 회사명까지 쓰는 API는 한 번에 가져온다
    @Query("SELECT s FROM Stock s JOIN FETCH s.company WHERE s.delistedDate IS NULL")
    fun findListedWithCompany(): List<Stock>
}
```

- 연관관계는 N 쪽 `@ManyToOne` 단방향이 기본. `@OneToMany`는 꼭 필요할 때만 추가합니다.
- N:M은 `@ManyToMany` 대신 연결 엔티티(`@ManyToOne` 두 개)로 만듭니다.
- 응답은 엔티티가 아니라 DTO로 반환합니다 (`open-in-view=false`).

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
chmod +x gradlew   # 처음 한 번 (실행 권한이 없을 때)
./gradlew bootRun
```

- Spring Boot가 `compose.yaml`을 읽어 MySQL 컨테이너가 꺼져 있으면 자동으로 띄우고 접속합니다.
- 상태 확인: http://localhost:8080/actuator/health

## 데이터베이스 관리 규칙

- 테이블 생성·변경은 **Flyway 마이그레이션 파일로만** 합니다. 스키마의 기준은 Flyway 하나입니다.
  - Python 수집기는 테이블을 **읽고 쓰기만** 하고, 테이블을 만들거나 바꾸지 않습니다 (ORM 자동 생성 기능 사용 금지).
  - Kotlin과 Python이 같은 테이블을 쓰므로, 컬럼을 바꾸면 양쪽 코드를 함께 수정합니다.
  - 위치: `src/main/resources/db/migration/`
  - 파일명: `V1__init.sql`, `V2__add_dividend.sql`처럼 버전 번호를 붙입니다.
  - 이미 적용된 파일은 수정하지 않고, 새 버전 파일을 추가합니다.
- JPA 엔티티와 테이블 구조가 다르면 앱이 시작되지 않습니다 (`ddl-auto=validate`).
- DBeaver에서 테이블 구조를 직접 수정하지 않습니다.
- ERD([docs/erd/erd.dbml](docs/erd/erd.dbml))를 먼저 고치고, 같은 변경을 마이그레이션 파일로 옮깁니다.
- 고정된 값 목록(시장, 보고서 종류 등)은 MySQL `ENUM` 대신 **`VARCHAR` + `CHECK` 제약 + 코드 enum**으로 관리합니다. JPA는 `@Enumerated(EnumType.STRING)`만 씁니다.
- 수집 데이터는 soft delete(`deleted_at`)를 쓰지 않습니다. 상장폐지 같은 변화는 상태 컬럼(`delisted_date`)으로 표현합니다.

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
├── docs/
│   └── erd/                         # ERD (DBML, dbdiagram 레이아웃)
├── tr_cd/                           # 증권사 API 명세 자료 (TR 문서)
├── src/                             # API 서버 (Kotlin, Spring Boot)
│   ├── main/
│   │   ├── kotlin/com/finminer/     # 애플리케이션 코드
│   │   └── resources/
│   │       ├── application.properties
│   │       └── db/migration/        # Flyway SQL 파일 (스키마의 기준)
│   └── test/kotlin/com/finminer/    # 테스트
├── collector/                       # 수집기 (Python) — 예정
│   ├── pyproject.toml
│   └── finminer_collector/
│       ├── sources/                 # 출처별 어댑터 (krx, dart, kis, ls)
│       ├── jobs/                    # 수집 작업 (일봉, 공시, 재무, 배당, VI)
│       ├── queue/                   # Redis Streams 작업 큐, 워커, 호출 제한
│       ├── db/                      # MySQL 저장 (upsert)
│       └── enums.py                 # DB CHECK 제약과 같은 값
└── research/                        # 분석·백테스트 (Python, 4단계) — 예정
```

## 면책

이 프로젝트의 데이터와 분석 결과는 개인 연구용이며, 투자 권유가 아닙니다. 데이터의 정확성을 보장하지 않으며, 투자 판단과 그 결과의 책임은 본인에게 있습니다.
