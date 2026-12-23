# collector

Python 수집기. 출처(공공데이터포털, DART, LS증권, 네이버)에서 데이터를 받아 PostgreSQL에 멱등 upsert합니다.

- 테이블은 만들지 않고 읽기·쓰기만 한다. 스키마의 기준은 `api/`의 Flyway 마이그레이션.
- 접속 정보는 저장소 루트의 `.env`를 쓴다 (`POSTGRES_*`, `REDIS_PASSWORD`).
- 의존성은 uv로 관리한다 (`pyproject.toml` + `uv.lock`).

## 실행

```bash
cd collector
uv sync
uv run python -m finminer_collector worker                       # 작업 큐 워커
uv run python -m finminer_collector enqueue <작업종류> --params '{"k": "v"}' --target-date 2026-12-21
uv run pytest                                                    # 테스트 (Docker 필요)
```

PostgreSQL·Redis는 루트에서 `docker compose up -d`로 띄운다.

## 구조

| 모듈 | 역할 |
|---|---|
| `config.py` | `.env` 읽기 (DB, Redis, 큐 설정) |
| `db.py` | 연결 풀, 묶음 멱등 upsert(`INSERT ... ON CONFLICT DO UPDATE`), `종목코드 → stock_id` 맵 |
| `jobqueue.py` | Redis Streams 작업 큐와 워커 |
| `ratelimit.py` | 출처별 토큰 버킷 (Redis, 여러 워커가 한도 공유) |
| `runs.py` | `collection_run`, `collection_failure` 기록 |
| `sources/base.py` | 출처 어댑터 기반. 허용된 조회 경로만 호출 |
| `jobs.py` | 작업 종류 → 핸들러 등록 |
| `sources/ls.py` | LS증권 어댑터 (토큰 공유, TR별 호출 제한, 연속 조회) |
| `stock_master.py` | 종목 마스터 (t9945 → `stock`, `stock_history`) |
| `retry_failures.py` | 미해결 실패(`collection_failure`) 재수집 |
| `daily_price.py` | 원주가 일봉 (t8410 → `daily_price`, 첫 거래일로 상장일) |
| `investor_flow.py` | 투자자별 일별 순매수 (t1717 → `daily_investor_flow`) |
| `log.py` | 로그 마스킹, JSON 형식, 작업 문맥, 작업 종류별·날짜별 파일 (`LOG_DIR`) |

## 작업 큐 (Redis Streams)

```
XADD job:collect  {"job": "{\"type\": \"...\", \"params\": {...}, \"target_date\": \"2026-12-21\", \"attempt\": 1, \"id\": \"...\"}"}
        │  스케줄러, Kotlin 관리 API, 워커(후속 작업)
        ▼
컨슈머 그룹 collectors ── 워커가 꺼냄 ── 처리 ── 데이터 upsert + collection_run SUCCESS (한 트랜잭션) ── XACK
                               │
                               ├─ 실패: collection_run FAILED, 지연 큐(job:collect:delayed)에 지수 백오프로 재등록
                               │         한도(기본 3회) 넘으면 collection_failure 기록 후 포기
                               └─ 워커가 죽음: ACK가 없어 미처리 목록에 남음 → 5분 뒤 다른 워커가 XAUTOCLAIM으로 회수
```

- 메시지는 JSON이라 Kotlin API도 같은 형식으로 넣을 수 있다.
- 실패한 작업의 데이터는 롤백된다. 일부 대상(종목 하나 등)만 실패하면 핸들러가 `ctx.record_failure()`로 남기고 계속 진행한다.

## 수집 작업

| 작업 종류 | 하는 일 | params |
|---|---|---|
| `ls.stock_master` | LS t9945 현재 상장 종목 반영: 신규·종목명·시장 변경(이력)·폐지(추정). ETF·ETN·X클래스 제외 | 없음 (target_date 없으면 오늘) |
| `ls.investor_flow` | LS t1717 투자자별 일별 순매수 (KRX, 투자자 15종, 가로형 1행/일) | `stock_codes`(없으면 그날 상장 중 전 종목), `from`, `to` 또는 `lookback_days` (없으면 target_date 하루) |
| `ls.daily_price` | LS t8410 원주가 일봉 (KRX, sujung=N). 1985-01-04부터 받으면 첫 거래일로 `listed_date`를 채움 | `stock_codes`, `from`, `to` 또는 `lookback_days` (없으면 target_date 하루) |
| `collector.retry_failures` | 미해결 실패를 원래 조건으로 다시 넣음. 종목 단위 실패는 실패한 종목만, 작업 전체 실패는 작업 전체. 성공하면 해결, 또 실패하면 `retry_count` 증가 | `job_names`, `max_retry_count`(기본 5), `limit` |

```bash
# 매일: 종목 마스터를 먼저, 그다음 수급
uv run python -m finminer_collector enqueue ls.stock_master --target-date 2026-12-21
# 매일 (장 마감 후): 상장 중 전 종목, 그날 하루
uv run python -m finminer_collector enqueue ls.investor_flow --target-date 2026-12-21
# 백필: 종목마다 작업 하나씩, 여러 종류면 번갈아 (기본 시작일: 수급 2004-01-02, 일봉 1985-01-04)
uv run python -m finminer_collector backfill ls.investor_flow ls.daily_price --to 2026-12-21 --limit 5
```

재수집:

```bash
uv run python -m finminer_collector enqueue collector.retry_failures
uv run python -m finminer_collector enqueue collector.retry_failures --params '{"job_names": ["ls.investor_flow"]}'
```

- `retry_count`가 5 이상인 실패와 `UNKNOWN_JOB`은 자동 재시도에서 빠진다. `collection_failure`에서 원인을 보고 처리한다.
- 종목 단위 재수집을 지원하려면 핸들러가 대상마다 `ctx.record_failure(대상, tr_id=...)` / 성공 시 `ctx.resolve(대상)`를 부르고,
  `retry_failures.TARGET_PARAMS`에 대상 목록 params 이름을 등록한다.

## 새 수집 작업 추가하기

```python
from finminer_collector.jobs import register
from finminer_collector.jobqueue import JobContext, JobResult
from finminer_collector.db import upsert, stock_id_map

@register("daily_price")
def collect_daily_price(ctx: JobContext, params: dict) -> JobResult:
    ids = stock_id_map(ctx.conn, as_of=ctx.job.target_date_value)   # 한 번에 읽기 (행마다 SELECT 금지)
    rows = ...                                                       # 출처 어댑터로 받기
    upsert(ctx.conn, "daily_price", rows, ["stock_id", "trade_date"])
    return JobResult(total_count=len(rows), success_count=len(rows))
```

## 출처 어댑터 규칙

- `SOURCE`는 DB CHECK 제약 값(`DATA_GO_KR`, `LS`, `DART`, `NAVER`, `CALC`)만. 모든 행에 `source`를 기록한다.
- `ALLOWED_PATHS`에는 조회 전용으로 확인한 경로만 넣는다. 주문·정정·취소 같은 쓰기 API는 넣지 않는다 (목록에 없으면 요청 자체가 막힘).
- `RATE_LIMIT`은 약관·문서로 확인한 한도보다 보수적으로 둔다.
- 실패하면 같은 출처로 재시도한다. 다른 출처로 자동 전환하지 않는다.
