# 서버 배포와 운영 (#41)

GCP VM `finminer-dev` 한 대에서 `compose.yaml`로 PostgreSQL·Redis·수집기를 띄운다. API(Spring)는 서비스 화면(M3) 때 올린다.

## 구성

```
Mac ── PR merge ──▶ GitHub main ◀── git pull ── VM ~/dev/finminer
                                                 │ scripts/deploy.sh
                                                 ├─ postgres   (상시, 데이터 /mnt/data/docker 볼륨)
                                                 ├─ redis      (상시, 작업 큐·토큰·호출 제한)
                                                 ├─ collector  (상시 워커, 이미지는 서버에서 빌드)
                                                 └─ flyway     (배포 때 한 번: V1, V2 ... 적용)

cron ── scripts/enqueue.sh ──▶ redis 작업 큐 ──▶ collector 워커 ──▶ LS API → PostgreSQL
```

| 컨테이너 | 띄우는 법 | 비고 |
|---|---|---|
| postgres, redis | `docker compose up -d --wait postgres redis` | 포트는 127.0.0.1에만 |
| collector | `docker compose --profile collector up -d collector` | 워커 2개(`scale: 2`). non-root, 읽기 전용 파일 시스템, 권한 없음, 열린 포트 없음 |
| flyway | `docker compose --profile migrate run --rm flyway` | API의 Flyway와 같은 이력 테이블 |

collector·flyway는 profile이 있어야 뜬다. 로컬 `./gradlew bootRun`(compose 자동 기동)이나 `docker compose up`에서는 뜨지 않는다.

## 처음 배포

1. **서버 `.env`에 키 넣기** (권한 600). 이름은 `.env.example`과 같다. 값은 로컬과 다를 수 있다.

   | 키 | 비고 |
   |---|---|
   | `POSTGRES_HOST`, `POSTGRES_PORT` | 서버 셸에서 접속할 때 값 (`127.0.0.1`, 포트). 컨테이너 안에서는 compose가 `postgres:5432`로 덮어쓴다 |
   | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | 이미 있는 DB 값 그대로 |
   | `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD` | 비밀번호는 서버에서 새로 생성 (`openssl rand -base64 32`) |
   | `LS_APP_KEY`, `LS_APP_SECRET`, `LS_BASE_URL` | LS증권 Open API |
   | `DATA_GO_KR_SERVICE_KEY` | 공공데이터포털 |

2. **배포**: `cd ~/dev/finminer && scripts/deploy.sh`
   - main·깨끗한 작업 트리 확인 → `git pull --ff-only` → `.env` 키 확인 → postgres·redis → Flyway → 수집기 빌드·재시작
   - 데이터 볼륨은 지우지 않는다 (`down -v`, `volume rm` 금지)

3. **종목 마스터 첫 수집**: `scripts/enqueue.sh ls.stock_master --target-date today`
   - `docker compose --profile collector logs -f collector`로 끝날 때까지 본다 (약 2,800종목, 호출 2번)

4. **일봉·수급 백필 시험 → 전체** (일봉은 1985-01-04부터, 수급은 2004-01-02부터가 기본)
   ```bash
   scripts/enqueue.sh backfill ls.investor_flow ls.daily_price --to today --limit 5
   scripts/enqueue.sh backfill ls.investor_flow ls.daily_price --to today
   ```
   - 종목마다 두 작업을 번갈아 넣는다. 워커 2개가 t1717·t8410을 동시에 처리 (TR마다 호출 한도 버킷이 따로)
   - 예상: 수급 약 19시간, 일봉 약 10시간이 겹쳐서 돈다. 한 종목이 실패해도 다른 종목은 계속된다
   - 일봉 백필이 끝나면 1985년 이후 상장 종목의 `listed_date`(첫 거래일)가 채워진다

   - **수정주가 계수 백필 (#20)**: 일봉 백필이 끝난 뒤 (원주가를 DB에서 읽는다)
     ```bash
     scripts/enqueue.sh backfill ls.price_adjustment --to today --limit 5   # 시험: 005930 등 결과 확인
     scripts/enqueue.sh backfill ls.price_adjustment --to today
     ```
     - t1305(기간별주가) 전 기간으로 기준가(`daily_price.base_price`)를 채우고 이벤트를 만든다. 초당 1건, 페이지 수가 일봉 백필과 같아 약 10시간 (t1305 한 번에 500일을 주는지 확인 필요)
     - t1305는 t8410·t1717과 호출 한도 버킷이 따로라, 다른 수집과 겹쳐도 서로 느려지지 않는다
     - 백필은 `job:backfill` 큐에 들어가고, 매일 수집(`job:collect`)이 언제나 먼저 처리된다 (#123). 18:30 수집이 밀리지 않으니 아무 때나 넣어도 된다
     - VM 종료(23:00)에 걸리면 큐에 남아 다음 날 06:00에 이어서 돈다
     - 결과: `price_adjustment_event` (BASE_PRICE: 기준가 / 전일 종가, 기준가가 없는 날만 LS_RATE). 검증 로그: `base_close_mismatch`(t1305 종가 ≠ 원주가), `adjust_rate_mismatch`(기준가 비율 ≠ LS rate), `adjust_summary`

5. **DART 회사 매핑 (#125)**: `.env`에 `DART_API_KEY`를 넣고 `scripts/enqueue.sh dart.company --params '{"profile": "all"}'`
   - 첫 실행은 상장 회사 약 2,500개의 결산월(기업개황)을 받는다 (초당 5건, 약 10분). 이후 매일 07:40은 새 회사만
   - 결과: `company`, `stock.company_id`. 종목 → 회사는 N:1 (보통주·우선주가 같은 회사). 못 찾은 종목은 로그 `company_unmatched`(예시 포함)

6. **거래일 달력 (#12)**: `scripts/enqueue.sh calc.trading_calendar` (DB만 읽음, 몇 초). 이후 매일 일봉 뒤 자동
   - 과거는 일봉이 있는 날 = 거래일, 미래(내년 말까지)는 예상값 (`note = '예상·<사유>'`): 주말, 고정 KRX 휴장(신정·근로자의 날 5/1·연말 휴장, #145·#149), 공휴일(#149)을 뺀 값
   - 공휴일 먼저: 공공데이터포털 **한국천문연구원_특일 정보** 활용 신청 → `scripts/enqueue.sh datagokr.holiday --params '{"then": ["calc.trading_calendar"]}'`

7. **DART 공시 목록 (#16)**: 회사마다 2001년부터 (백필 큐, 회사 약 2,700개)
   ```bash
   scripts/enqueue.sh backfill dart.disclosure --to today --limit 3   # 시험
   scripts/enqueue.sh backfill dart.disclosure --to today
   ```
   - 목록(메타데이터)만, 원본·정정본 모두. `available_date` = 접수 다음 거래일 (거래일 달력 #12 먼저)
   - 이후 매일 20:00 시장 전체 최근 7일
   - DART는 초당 1건(#137), 하루 예산 19,000건(`DART_DAILY_BUDGET`, 개인 키 한도 하루 2만 건, #141). 예산을 넘거나 DART가 `020`을 주면 작업을 실패로 치지 않고 다음 날 06:10으로 미룬다 (#135, 로그 `job_deferred`)
   - 회로 차단기 (#137): 재시도까지 실패한 DART 호출이 연속 3번이면 2시간 쉬고, 그동안의 작업은 미룬다 (로그 `dart_breaker_open`). 손으로 풀려면 `redis-cli ... DEL rate:dart:breaker`
   - 중간에 멈춘 백필을 다시 넣을 때: `scripts/enqueue.sh backfill dart.disclosure --to today --missing` (아직 공시가 없는 회사만)

8. **배당 (#18)**: 공공데이터포털 주식배당정보 전체 (조건 없이 1만 건씩 8페이지, 1~2분). 백필과 매일 갱신이 같은 작업
   ```bash
   scripts/enqueue.sh datagokr.dividend
   ```
   - 우리 종목(ISIN)만, 일반배당만. 무배당·차등배당은 저장하지 않는다. 현금배당은 실제 금액이 있는 행만
     (금액 없이 배당률만 있는 옛 행은 그 당시 액면을 알아야 해서 건너뜀. 로그 `dividend_summary`의 건너뜀 수)
   - 배당락일 = 기준일 직전 거래일 (거래일 달력 #12 먼저). 결산·중간·분기 구분은 결산월과 기준일로 추정
   - 하루 한도 1만 건(API마다), 예산 9,000. 넘거나 `22`면 다음 날 06:10으로 미룬다. 이용 조건: 공공누리 제2유형(상업적 이용 금지)
   - 이후 평일 20:40 전체 다시 받기

9. **수정주가·총수익 지수 (#159)**: `daily_price_adjusted` 첫 계산 (전 종목, 백필). 일봉·수정 계수(#20)·배당(#18)이 있은 뒤
   ```bash
   scripts/enqueue.sh calc.price_adjusted --params '{"stock_codes": ["005930"]}'   # 시험
   scripts/enqueue.sh calc.price_adjusted                                           # 전 종목 (첫 실행은 전부 전체 계산)
   ```
   - 이후 평일 20:40 배당 뒤 자동 (`then`). 최근 45일보다 앞의 입력이 같은 종목은 최근 45일만, 과거가 바뀐 종목(새 수정 이벤트, 옛 배당 정정, 옛 일봉 재수집)만 전체 (#171)
   - 지문과 상관없이 다시: `--params '{"full": true}'`
   - 현금배당은 배당락일에 반영, 주식배당은 수정 계수에 있어 제외. 2001년 이전은 금액 없는 배당이 빠져 지수가 낮다
   - **수정 이벤트 규칙이 바뀌면** (#170 LS 비율 검증 등) t1305를 다시 부르지 않고 저장된 기준가·LS rate로 전 기간 이벤트를 다시 만든 뒤 계산한다. DB만 읽는다 (LS 호출 없음)
     ```bash
     scripts/enqueue.sh ls.price_adjustment --params '{"from": "1985-01-01", "to": "<오늘>", "no_fetch": true, "then": ["calc.price_adjusted"]}'
     ```
     이벤트가 바뀐 종목만 전체 다시 계산된다 (지문). 로그 `adjust_rate_rejected`(뺀 LS 비율), `adjust_series_break`(수정주가 시작일). 18:30 일봉 → 수정 계수와 겹치지 않는 시각에

10. **DART 재무제표 (#17)**: 회사마다 2015 사업연도부터 (백필 큐, 회사 약 2,700개). 공시 목록(#16)이 먼저 있어야 한다
   ```bash
   scripts/enqueue.sh backfill dart.financial --to today --limit 3   # 시험
   scripts/enqueue.sh backfill dart.financial --to today
   ```
   - 공시 목록에 있는 정기보고서(사업·반기·분기)만 부른다. 연결 먼저, 없으면 별도. 자본변동표 제외
   - 정정공시는 API가 최종본만 줘서, 백필 정정본은 **정정일**을 `available_date`로(보수적), 원본 공시일은 `first_available_date`
   - 이미 받은 최신 버전은 다시 부르지 않아 백필을 다시 넣어도 된다. 예상 호출 약 13만~16만
   - 백필 큐 작업은 DART를 하루 16,000건까지만 쓴다 (`DART_BACKFILL_BUDGET`, #179). 남는 약 3,000건으로 매일 20:00 공시·재무가 제때 돈다. 평일 약 8~10일, 넘으면 다음 날 06:10으로 미룸
   - 이후 평일 20:00 공시 목록 뒤 자동 (`then`): 그 기간에 올라온 정기보고서의 새 버전만

11. **금융위 주식시세 (#185)**: 2020-01-02부터 (호출은 평일 하루 1번, 약 1,800번, 하루 한도 9,000 안). 공공데이터포털 **금융위원회_주식시세정보** 활용 신청 (같은 키, **V3 경로만 됨**)
   ```bash
   scripts/enqueue.sh datagokr.stock_price --params '{"from": "2020-01-02", "to": "<오늘>"}'
   ```
   - 받은 뒤 이전상장일 이벤트를 고치려면 수정 계수를 저장된 값으로 다시 (9번의 `no_fetch`, LS 호출 없음)
   - 이후 평일 18:00 최근 10일 자동. 이용 조건: 공공누리 제1유형 (출처 표시)

12. **지수 일봉 (#26)**: 코스피(001) 1989-01-26, 코스닥(301) 1996-07-01부터 (LS t8429, 호출 약 36번, 1분 안팎)
   ```bash
   scripts/enqueue.sh ls.index_daily --params '{"from": "1985-01-01", "to": "<오늘>"}'
   ```
   - 이후 평일 18:30 일봉과 함께 최근 14일 자동

13. **cron 등록**: `crontab -l`로 지금 내용을 확인한 뒤 `crontab deploy/crontab.example` (이 파일이 crontab 전체, 백업 줄 포함)

## 진행 확인

`scripts/progress.sh`: 최근 24시간 작업 상태, 최근 1시간 처리 수, 처리 중 작업, 큐, 미해결 실패, 오늘 오류 로그, 워커 재시작, 데이터 디스크.

## 다시 배포 (코드가 바뀌었을 때)

`scripts/deploy.sh [all|app|api|web|collector|airflow]` 한 번 (#120, #188, #203). 바뀐 쪽만 배포한다.

| 대상 | 하는 일 | 언제 |
|---|---|---|
| `all` (기본) | Flyway → 수집기 빌드·재시작 → API·웹 빌드·재시작·gateway | 둘 다 바뀌었을 때 |
| `app` | Flyway → API·웹 빌드·재시작·gateway. **수집기는 건드리지 않는다** | API·웹이 함께 바뀌었을 때, 백필 중에도 |
| `api` | Flyway → API 빌드·재시작·gateway (웹 저장소 pull 안 함) | API만 바뀌었을 때 |
| `web` | finminer-web pull → 웹 빌드·재시작·gateway. **Flyway 건너뜀** (웹은 DB를 쓰지 않음) | 프론트만 바뀌었을 때 |
| `airflow` | Flyway → airflow 계정·DB → 메타DB 스키마 → Airflow 4개 컨테이너 (#203). 수집기·API는 그대로 | Airflow 설정·이미지가 바뀌었을 때 (DAG 파일만 바뀌면 `git pull`로 충분) |
| `collector` | Flyway → 수집기 빌드·재시작 | 수집기만 바뀌었을 때 |

끝에 빌드가 남긴 것을 정리한다 (#156): 이름표 없는 옛 이미지(`docker image prune -f`)와 빌드 캐시(최근 2GB만 남김, `docker builder prune -f --keep-storage 2GB`). 배포마다 루트 디스크(`/var/lib/containerd`)에 쌓이기 때문이다. 볼륨(DB·Redis)은 건드리지 않는다. 손으로 정리할 때도 `--volumes`, `volume prune`, `down -v`는 쓰지 않는다.

pull로 `deploy.sh` 자신이 바뀌면 같은 대상으로 새 버전을 다시 실행한다 (예전 스크립트 + 새 compose 조합 방지). `logs` 아래에 지금 계정이 쓸 수 없는 폴더가 있으면 고치는 명령을 알려 주고 멈춘다.
**백필 같은 긴 작업 중에는 수집기를 배포하지 않는다** (`all`·`collector`는 워커가 재시작되고 처리 중이던 작업은 처음부터 다시 한다). API·웹만이면 `app`·`api`·`web`으로.
gateway는 대상과 상관없이 매번 다시 띄운다 (Caddyfile을 다시 읽게, 몇 초 끊김). `--no-deps`라 api·web을 함께 다시 만들지 않는다 (#188).
새 Flyway 마이그레이션이 있으면 대상과 상관없이 적용되므로, 수집기가 쓰는 테이블을 바꾸는 마이그레이션은 긴 작업이 끝난 뒤에 배포한다. 워커는 SIGTERM을 받으면 지금 작업까지 하고 멈춘다 (최대 60초). 그 안에 못 끝낸 작업은 다시 뜬 워커가 회수해 처음부터 다시 한다 (저장은 멱등).

## 매일 일정 (KST)

VM은 **평일 06:00에 켜지고 매일 23:00에 꺼진다** (GCP 인스턴스 일정 `finminer-dev-schedule`, `infra/`, #97·#138). 24시간 대비 약 51% 가동.
cron([`deploy/crontab.example`](../deploy/crontab.example))은 켜져 있는 시간에만 작업을 둔다. 등록은 `crontab deploy/crontab.example` (crontab 전체를 이 파일로 바꿈).

| 시각 | 작업 | 비고 |
|---|---|---|
| 평일 06:00 | VM 시작 (GCP) | 컨테이너는 `restart: unless-stopped`로 자동 기동 |
| 평일 06:30 | 로그 정리 | 90일 지난 `logs/collector` 파일 삭제 |
| 평일 07:30 | `ls.stock_master` | 장 전. 신규 상장·종목명·시장 변경, 폐지(추정) |
| 평일 07:50 | `datagokr.holiday` → `calc.trading_calendar` | 공휴일 올해·내년 (호출 2번, #149), 이어서 달력 다시 계산 |
| 평일 18:00 | `datagokr.stock_price` **최근 10일** | 금융위 주식시세 (#185, 하루 호출 1번). 날짜별 시장 구분 → 수정 계수의 이전상장일 판단. 자료가 올라오는 시각은 확인 필요라 최근 10일을 다시 받음 |
| 평일 18:30 | `ls.daily_price`, `ls.investor_flow`, `ls.index_daily`(#26, 코스피·코스닥, 호출 2번) **최근 14일** (`lookback_days`) | 워커 2개가 동시에 약 50분. 종목당 호출 1번이라 하루치와 같고, 꺼졌던 날·실패·늦은 정정을 메움 (확정 시각은 확인 필요) |
| 평일 20:00 이어서 | `dart.financial` | 새로 올라온 정기보고서(원본·정정본)의 재무제표 (#17) |
| 평일 20:30 | DB 백업 (`deploy/backup/pg_backup.sh`) | `pg_dump` → `/mnt/data/backup` → GCS(30일). 로컬은 최근 2개만 (#194). 수집 뒤, 종료 전 |
| 평일 20:40 | `datagokr.dividend` → `calc.price_adjusted` | 배당 전체 다시 받기 (호출 8번, 1~2분, #18), 이어서 수정주가·총수익 지수 (#159) |
| 평일 21:00 | `collector.retry_failures` | 미해결 실패 재수집 |
| 매일 23:00 | VM 종료 (GCP) | 워커는 하던 작업까지 하고 멈춤. 남은 작업은 큐에 남아 다음 날 이어서 |
| 매일 04:00 | 데이터 디스크 스냅샷 (GCP) | VM 밖에서 찍혀 꺼져 있어도 됨 |

**꺼져 있을 때 접속**: Mac에서 `gcloud compute instances start finminer-dev --zone asia-northeast3-c`. 그날 23:00에 다시 꺼진다.

**며칠 꺼져 있었으면**: 다음 수집이 최근 14일을 받으므로 2주 안의 공백은 자동으로 메워진다. 더 길면 손으로:
`scripts/enqueue.sh ls.investor_flow --target-date today --params '{"lookback_days": 60}'`

**긴 백필을 돌릴 때**: 23:00에 끊기지 않게 일정을 잠시 뺀다. `infra/__main__.py`에서 VM의 `resource_policies` 줄을 주석 처리하고 `pulumi up` → 백필 → 다시 되돌리고 `pulumi up`. 끊겨도 작업은 잃지 않지만(큐에 남음) 처리 중이던 종목은 처음부터 다시 한다.

## 로그

| 로그 | 위치 | 보는 법 |
|---|---|---|
| **수집 워커 (파일, 보관용)** | `~/dev/finminer/logs/collector/<작업 종류>/<YYYY-MM-DD>.log` (JSON 한 줄씩, KST 날짜, 90일). 작업 밖 로그는 `worker/`. **재배포해도 남음** | `tail -f logs/collector/ls.daily_price/$(date +%F).log` |
| 수집 워커 (stdout) | collector 컨테이너 stdout (JSON 한 줄씩, 20MB × 5 회전). 컨테이너를 새로 만들면 지워짐 | `docker compose --profile collector logs -f collector` |
| cron 넣기 결과 | `~/app/logs/enqueue.log` (JSON 한 줄씩) | `tail ~/app/logs/enqueue.log` |
| 실행 이력 | DB `collection_run`, 실패는 `collection_failure` | 아래 SQL |
| 백업 | `~/app/backup/backup.log` | |

워커 로그 필드:

| 필드 | 뜻 |
|---|---|
| `ts`, `level`, `logger`, `msg` | 시각(KST), 수준, 모듈, 메시지 |
| `job_type`, `job_id`, `run_id`, `attempt` | 작업 처리 중인 로그에 자동으로 붙음 |
| `event` | `job_start`, `job_done`(`status`, `duration_ms`, `total_count`, `success_count`), `job_gave_up`, `ls_retry`(`tr_cd`, `retry_attempt`, `delay_sec`), `ls_retry_exhausted`, `target_failed`(`stock_code`, `error_code`), `price_anomaly`(`stock_code`, `count`. OHLC 불일치, 종목마다 한 줄), `sum_mismatch`(`kind`, `stock_code`, `count`, `first_date`, `last_date`, `max_diff`. 종목마다 한 줄), `base_close_mismatch`(`stock_code`, `count`, `first_date`, `last_date`. t1305 종가 ≠ 원주가라 기준가 저장 안 함, #20), `adjust_rate_mismatch`(`stock_code`, `count`. 기준가 비율이 LS rate 반올림 범위 밖이거나 rate만 있음 → rate 사용), `base_unflagged_ignored`(`stock_code`, `count`. LS 표시 없는 기준가 차이 중 NXT 개장 뒤·거래량 0인 날, 이벤트로 안 씀), `adjust_summary`(`base_events`, `rate_events`, `mismatch_count`, `count`, `ignored_count`), `redis_error`(`delay_sec`, `count`)·`redis_recovered`, `fatal`(비정상 종료), `enqueued`, `backfill_enqueued`, `follow_up_enqueued`(`kind`. params "then"으로 이어서 넣은 작업)·`follow_up_unknown`, `heartbeat_lost`(처리 중인 작업을 다른 워커가 가져감)·`heartbeat_error`, `job_deferred`(`delay_sec`. 실패가 아니라 미룸, 예: DART 하루 예산), `dart_retry`(`delay_sec`, `retry_attempt`), `dart_breaker_open`(`count`, `delay_sec`. DART 연결 실패가 이어져 쉼) |

- 로그 파일은 서버 계정 소유라 `sudo` 없이 읽는다. 컨테이너가 서버 계정 uid로 돌기 때문 (`HOST_UID`, `scripts/deploy.sh`·`enqueue.sh`가 넘김)
- `logs/collector`는 스크립트가 먼저 만든다. Docker가 대신 만들면 root 소유가 돼 컨테이너가 쓰지 못한다
- 90일 지난 파일은 cron이 지운다 ([`deploy/crontab.example`](../deploy/crontab.example))

자주 쓰는 확인:

```bash
# 오늘 경고 이상만 (모든 작업)
grep -h -E '"level": "(WARNING|ERROR)"' logs/collector/*/$(date +%F).log
# 작업 종류별 오늘 완료 건수
grep -c '"event": "job_done"' logs/collector/*/$(date +%F).log
# LS 재시도가 얼마나 나는지
docker compose --profile collector logs --no-log-prefix collector | grep -c '"event": "ls_retry"'
```

```sql
-- 수정주가 계수 (#20): 방법별 개수, 추정 비율이 큰 종목
SELECT method, count(*), count(DISTINCT stock_id) FROM price_adjustment_event GROUP BY method;
SELECT s.stock_code, s.name, e.event_date, e.ratio, e.ls_rate FROM price_adjustment_event e
JOIN stock s ON s.id = e.stock_id WHERE e.method = 'BASE_PRICE' AND e.ls_rate IS NULL ORDER BY e.event_date DESC LIMIT 20;  -- rate 표시 없는 이벤트
SELECT count(*) FILTER (WHERE base_price IS NOT NULL) AS with_base, count(*) FROM daily_price;                                  -- 기준가 채워진 비율
-- 최근 실행
SELECT job_name, target_date, status, total_count, success_count, finished_at - started_at AS took
FROM collection_run ORDER BY id DESC LIMIT 20;
-- 미해결 실패
SELECT r.job_name, f.target_key, f.error_code, f.retry_count, f.created_at
FROM collection_failure f JOIN collection_run r ON r.id = f.run_id
WHERE f.resolved_at IS NULL ORDER BY f.id DESC LIMIT 50;
```

DB는 Mac에서 IAP 터널로 본다: `gcloud compute ssh finminer-dev --tunnel-through-iap -- -L 15432:localhost:5432 -N` → `localhost:15432`

## LS 호출이 전부 실패할 때

- 로그 `ls_retry_exhausted`가 TR·종목과 상관없이 이어지면 먼저 LS 쪽인지 토큰인지 가린다
- 토큰: 수집기는 토큰을 Redis `token:ls`에 두고 함께 쓴다. LS는 무효가 된 토큰에 401 대신 500을 주기도 해서(12/25 실측) 수집기는 처음 만난 500에 토큰을 한 번 새로 받는다 (#126, 로그 `ls_token_refresh`)
- 그래도 계속 실패하면 워커를 멈추고(`docker compose --profile collector stop collector`, 큐는 남음) LS 공지·점검을 확인한 뒤 다시 켠다. 실패한 종목은 `scripts/enqueue.sh collector.retry_failures`
- 손으로 토큰을 버리려면 `redis-cli ... DEL token:ls` (다음 호출이 새로 받음). 시험 호출도 수집기 클라이언트(`LsClient`)로 해서 공용 토큰을 쓴다 (따로 받으면 한 앱 키에 토큰 하나만 유효한 방식일 때 공용 토큰이 무효가 될 수 있음, 확인 필요)

## 웹·API 공개 (#109)

```
브라우저 ─HTTPS─▶ GCP 로드밸런서 (고정 IP, Google 관리 인증서)
                   └ IAP: 허용한 Google 계정만 ─▶ VM:8088 gateway(Caddy) ─┬─ /      ─▶ web (finminer-web)
                                                                        └─ /api/* ─▶ api ─▶ postgres (읽기 전용)
```
- VM에 외부 IP 없음. GCP 방화벽은 Google 로드밸런서·헬스체크 대역에서 8088만 허용
- **증권사 시세 재배포 방지**: 약관 확인 전까지 IAP로 본인만
- VM이 꺼진 시간(평일 23:00~06:00, 주말)에는 502. 로드밸런서 요금은 24시간 (월 약 $18~, 확인 필요)

### 처음 한 번 (서버)

1. **읽기 전용 DB 계정** `finminer_ro`: [docs/local-dev.md](local-dev.md)의 "읽기 전용 계정"
2. **서버 `.env`에 추가**
   ```
   API_DB_USER=finminer_ro
   API_DB_PASSWORD=<finminer_ro 비밀번호>
   GATEWAY_BIND=0.0.0.0
   ```
   `GATEWAY_BIND=0.0.0.0`: 로드밸런서가 VM 내부 IP:8088로 온다. VM에 외부 IP가 없고 방화벽이 Google 대역만 허용하므로 인터넷에서 직접 닿지 않는다
3. **finminer-web 받기 (비공개 저장소, 읽기 전용 배포 키)**
   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/finminer-web-deploy -N "" -C "finminer-dev deploy (read-only)"
   cat ~/.ssh/finminer-web-deploy.pub
   ```
   GitHub `liam-timber/finminer-web` → Settings → Deploy keys → Add deploy key: 위 공개키, **Allow write access 끔**
   ```bash
   cat >> ~/.ssh/config <<'CFG'
   Host github-finminer-web
     HostName github.com
     User git
     IdentityFile ~/.ssh/finminer-web-deploy
     IdentitiesOnly yes
   CFG
   chmod 600 ~/.ssh/config
   git clone git@github-finminer-web:liam-timber/finminer-web.git ~/dev/finminer-web
   ```
   `deploy.sh`는 `../finminer-web`(= `~/dev/finminer-web`)을 찾는다. 다른 곳이면 `.env`에 `WEB_SRC_DIR`
4. `scripts/deploy.sh app` (또는 `all`) → `== 웹·API` 단계에서 api·web 빌드, gateway 재시작, `gateway 확인: 200`

### 처음 한 번 (GCP·DNS)

1. Pulumi 스택 설정 (git 제외 파일): `pulumi config set webDomain <웹 주소>`, `pulumi config set --path 'iapMembers[0]' user:<Google 계정>`
   - **IAP용 OAuth 클라이언트는 콘솔에서 만든다** (Pulumi 원칙의 예외). Google 관리형 클라이언트는 조직 내부 사용자만 받아
     조직 없는 개인 gmail은 허용해도 "You don't have access"가 나고, 외부 사용자용 동의 화면·클라이언트를 만드는 API는 없다 (`gcp.iap.Brand`·`Client`는 내부용, 지원 중단).
     1. Google Auth Platform → Branding(앱 이름·지원 이메일) → Audience: **External**, Test users에 허용할 계정 추가
     2. Clients → Web application 생성 → 승인된 JavaScript 원본은 비움, 리디렉션 URI `https://iap.googleapis.com/v1/oauth/clientIds/<CLIENT_ID>:handleRedirect`
     3. `pulumi config set iapClientId <CLIENT_ID>`, `pulumi config set --secret iapClientSecret` (값은 프롬프트로. 명령줄에 쓰면 셸 기록에 남는다)
   - 계정을 늘리려면 `iapMembers`와 Test users **둘 다**에 추가
2. `pulumi preview --diff` → `pulumi up` → 출력 `web_ip`
3. DNS: 웹 주소의 **A 레코드 → `web_ip`**
4. Google 관리 인증서 발급 대기 (DNS 반영 뒤 수십 분~수 시간). 상태: `gcloud compute ssl-certificates describe finminer-web-cert --global --format='value(managed.status)'` → `ACTIVE`
5. 브라우저에서 `https://<웹 주소>` → Google 로그인 → 화면

### web 컨테이너 조건 (finminer-web Dockerfile)
- 저장소 루트에 `Dockerfile`. 빌드 결과는 정적 파일 + SPA 라우팅 (모르는 경로는 `index.html`)
- **non-root, :8080**, 특별한 리눅스 권한 없이 동작 (compose가 `cap_drop: ALL`, 읽기 전용 파일 시스템, `/tmp`만 쓰기)
- API는 같은 출처 `/api` (API 주소를 빌드에 넣지 않는다)

## Airflow (#203)

예약·순서·감시를 Airflow DAG가 맡는다 (A 방식). 개념·용어·동작 정리는 [airflow.md](airflow.md). **실행은 지금처럼 Redis 작업 큐 + 워커**가 하고, DAG는 큐에 작업을 넣고 `collection_run`으로 끝나기를 기다린다.
1단계(#203)는 Airflow를 띄우고 확인 DAG(`finminer_healthcheck`)까지, 2단계(#207)는 수집 DAG와 cron 이전.

| 컨테이너 | 하는 일 | 메모리 상한 (로컬 실측 사용량) |
|---|---|---|
| `airflow-apiserver` | 화면·API (127.0.0.1:8089에만) | 768MB (약 270MB) |
| `airflow-scheduler` | 예약에 맞춰 DAG 실행 (LocalExecutor, 동시 작업 4개, 작업이 이 안에서 돈다) | 768MB (약 260MB) |
| `airflow-dag-processor` | DAG 파일 해석 | 512MB (약 215MB) |
| `airflow-triggerer` | 기다리는 작업(deferrable 센서) | 384MB (약 225MB) |
| `airflow-db-init`, `airflow-init` | 한 번 돌고 끝남: airflow 계정·DB, 메타DB 스키마·관리자 | — |

- Airflow 3.4.1 공식 이미지 그대로 (redis·psycopg가 들어 있어 따로 설치 안 함). 메타DB는 같은 PostgreSQL 안의 `airflow` DB·계정 (finminer DB와 분리)
- DAG 파일: 저장소 `airflow/dags/` (읽기 전용 연결). `git pull`이면 반영된다. 새 DAG는 **꺼진 채로** 생긴다 (`DAGS_ARE_PAUSED_AT_CREATION`)
- 작업 로그: `logs/airflow/` (cron이 90일 지난 파일과 빈 폴더를 지운다, #207)
- 메모리 상한: 스왑 없는 VM이라 Airflow가 넘치면 Airflow 컨테이너만 재시작되고 DB·워커는 남는다
- 상태 검사 (#205): scheduler는 내장 HTTP(`:8974/health`), triggerer·dag-processor는 `airflow jobs check`(느려서 제한 60초). CPU 2개 서버에서 명령이 10초를 넘겨 unhealthy로 보였다 (실제로는 정상)

### 처음 한 번
1. 서버 `.env`에 네 줄 (값 만들기는 `.env.example`의 Airflow 설명):
   ```
   AIRFLOW_DB_PASSWORD=
   AIRFLOW_JWT_SECRET=
   AIRFLOW_FERNET_KEY=
   AIRFLOW_ADMIN_PASSWORD=
   ```
2. `scripts/deploy.sh airflow` → Flyway(V13) → airflow 계정·DB → 메타DB 스키마·관리자 → 4개 컨테이너 healthy 확인 (최대 6분). Airflow 이미지만 받고 Airflow 서비스만 올린다 (DB·Redis·수집기·API는 그대로, #205)
3. 화면 (Mac에서 IAP 터널): `gcloud compute ssh finminer-dev --zone asia-northeast3-c --tunnel-through-iap -- -L 8089:localhost:8089 -N` → `http://localhost:8089` (계정 admin, `.env`의 비밀번호)
4. 확인 DAG: 화면에서 `finminer_healthcheck`를 켜고 실행 → `check_redis`(큐 대기·처리 중 수), `check_db`(최근 24시간 실행 기록 상태별 수)가 초록이면 연결 정상. 서버 셸에서는
   ```bash
   docker compose exec -T airflow-scheduler airflow dags unpause finminer_healthcheck
   docker compose exec -T airflow-scheduler airflow dags trigger finminer_healthcheck
   docker compose exec -T airflow-scheduler airflow dags list-runs finminer_healthcheck
   ```

### 수집 DAG (#207)
| DAG | 예약 (KST) | 순서 | cron에서 대신하는 줄 |
|---|---|---|---|
| `finminer_morning` | 평일 07:30 | 종목 마스터 → DART 회사 / 공휴일 → 거래일 달력 | 07:30·07:40·07:50 |
| `finminer_evening` | 평일 18:30 | [주식시세, 일봉] → 수정 계수 / 일봉 → 달력 → 배당 / [수정 계수, 배당] → 수정주가. 수급·지수 나란히, 공시 → 재무 | 18:00·18:30(3줄)·20:00·20:40 |
| `finminer_retry` | 평일 21:00 | 실패 재수집 (저녁 DAG에 붙이면 앞 작업 실패가 가려져 따로) | 21:00 |

- 작업 하나 = 그룹 안의 `enqueue`(큐에 넣기) → `wait`(1분마다 `collection_run`의 그 job_id 마지막 행 확인). SUCCESS면 다음, FAILED면 실패(워커가 이미 재시도함), RUNNING·RETRYING·DEFERRED면 기다림
- 센서 제한 3시간. DART(공시·재무)는 2시간 안에 안 끝나면 **실패가 아니라 건너뜀** (예산이 차면 다음 날 06:10으로 미뤄지는 작업이라. 작업은 큐에 남아 이어서 돈다)
- 저녁 DAG는 22:45까지 (23:00 VM 종료 전), 놓친 날은 몰아서 돌리지 않는다 (catchup 없음, 일봉 등이 최근 14일을 다시 받음), 같은 DAG가 겹쳐 돌지 않는다
- `target_date`는 실행 시각의 KST 날짜 (cron `--target-date today`와 같음). 손으로 실행하면 그 순간의 KST 날짜
- 일봉 뒤 수정 계수·달력, 공시 뒤 재무, 배당 뒤 수정주가는 DAG가 순서를 맡는다. 수집 작업의 `then`은 cron 줄에서만 넘기므로 DAG로 옮기면 두 번 돌지 않는다
- **DAG를 켜는 순간 가장 최근에 지난 예약 시각의 실행이 한 번 바로 돈다** (로컬 실측: 켜자마자 전날 07:30 실행이 생김). 수집은 멱등이라 데이터는 괜찮지만, 저녁 DAG를 낮에 켜면 저녁 수집(약 1시간)이 낮에 한 번 돈다

### Airflow로 예약 옮기기 (#207)
cron과 DAG가 같은 작업을 둘 다 넣으면 두 번 돈다. 그래서 **DAG를 켜는 것과 cron 줄을 빼는 것을 같이** 한다.
1. 배포 (DAG는 꺼진 채로 생김): `git pull` (DAG 파일은 연결돼 있어 바로 보임). DAG 목록 확인 `docker compose exec -T airflow-scheduler airflow dags list`
2. **아침**: 07:30~08:00 아침 수집이 끝난 뒤 (켜는 순간 한 번 도는 게 그날 아침 실행과 같은 날짜라 무해)
   ```bash
   crontab -l > /tmp/crontab.before
   crontab -l | grep -v -e 'ls.stock_master' -e 'dart.company' -e 'datagokr.holiday' | crontab -
   docker compose exec -T airflow-scheduler airflow dags unpause finminer_morning
   ```
   다음 날 07:30 실행을 화면(또는 `airflow dags list-runs finminer_morning`)에서 확인
3. **저녁·재수집** (아침이 며칠 잘 돈 뒤): 21:00 재수집이 끝난 뒤 (켜는 순간의 실행이 그날 저녁 실행과 겹치지 않게)
   ```bash
   crontab -l > /tmp/crontab.before
   crontab -l | grep -v -e 'datagokr.stock_price' -e 'ls.daily_price' -e 'ls.investor_flow' -e 'ls.index_daily' \
     -e 'dart.disclosure' -e 'datagokr.dividend' -e 'collector.retry_failures' | crontab -
   docker compose exec -T airflow-scheduler airflow dags unpause finminer_evening
   docker compose exec -T airflow-scheduler airflow dags unpause finminer_retry
   ```
4. 다 옮기면 `crontab deploy/crontab.airflow.example` (로그 정리·백업만 남음)과 같은지 `crontab -l`로 확인
5. 되돌리기: DAG를 끄고(`airflow dags pause ...`) `crontab /tmp/crontab.before`

### 실행 기록 상태 (#203, V13)
`collection_run.status`: RUNNING → SUCCESS / FAILED(최종 실패) / RETRYING(다시 시도 예정) / DEFERRED(예산 초과 등으로 미룸).
같은 작업의 재시도·미룸은 같은 `job_id`로 행이 쌓이고, 마지막 행이 현재 상태다. 전에는 미룸도 FAILED로 남았다 (V13이 기존 미룸 행을 DEFERRED로 바꿈).

## 모니터링 (다음 단계: Prometheus·Grafana)

지금 로그 형식과 실행 이력은 아래 구성을 붙일 수 있게 맞춰 두었다.

| 무엇 | 도구 | 출처 |
|---|---|---|
| 로그 검색·집계 | Loki + Promtail(또는 Grafana Alloy) | Docker 로그의 JSON 필드 (`event`, `level`, `job_type`, `duration_ms` ...) |
| 수집 지표 | Prometheus | 수집기에 `/metrics` 추가 (작업 수·소요 시간·실패 수·LS 재시도 수·큐 길이) |
| DB·Redis·서버 | postgres_exporter, redis_exporter, node_exporter | |
| 대시보드·알림 | Grafana | Prometheus·Loki + PostgreSQL(`collection_run`, `collection_failure`) 직접 조회 |

- 모니터링 화면도 외부에 열지 않고 IAP 터널로만 본다
- 알림 후보: 그날 `ls.investor_flow`가 SUCCESS가 아님, 미해결 실패 급증, `ls_retry` 급증, 큐 적체, 디스크 사용률
