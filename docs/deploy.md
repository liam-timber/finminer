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

5. **cron 등록**: `crontab -l`로 지금 내용을 확인한 뒤 `crontab deploy/crontab.example` (이 파일이 crontab 전체, 백업 줄 포함)

## 진행 확인

`scripts/progress.sh`: 최근 24시간 작업 상태, 최근 1시간 처리 수, 처리 중 작업, 큐, 미해결 실패, 오늘 오류 로그, 워커 재시작, 데이터 디스크.

## 다시 배포 (코드가 바뀌었을 때)

`scripts/deploy.sh` 한 번. pull로 `deploy.sh` 자신이 바뀌면 새 버전으로 다시 실행한다 (예전 스크립트 + 새 compose 조합 방지). `logs` 아래에 지금 계정이 쓸 수 없는 폴더가 있으면 고치는 명령을 알려 주고 멈춘다.
**백필 같은 긴 작업 중에는 배포하지 않는다** (워커가 재시작되고 처리 중이던 작업은 처음부터 다시 한다). 워커는 SIGTERM을 받으면 지금 작업까지 하고 멈춘다 (최대 60초). 그 안에 못 끝낸 작업은 다시 뜬 워커가 회수해 처음부터 다시 한다 (저장은 멱등).

## 매일 일정 (KST)

VM은 **평일 06:00에 켜지고 매일 21:30에 꺼진다** (GCP 인스턴스 일정 `finminer-dev-schedule`, `infra/`, #97). 24시간 대비 약 46% 가동.
cron([`deploy/crontab.example`](../deploy/crontab.example))은 켜져 있는 시간에만 작업을 둔다. 등록은 `crontab deploy/crontab.example` (crontab 전체를 이 파일로 바꿈).

| 시각 | 작업 | 비고 |
|---|---|---|
| 평일 06:00 | VM 시작 (GCP) | 컨테이너는 `restart: unless-stopped`로 자동 기동 |
| 평일 06:30 | 로그 정리 | 90일 지난 `logs/collector` 파일 삭제 |
| 평일 07:30 | `ls.stock_master` | 장 전. 신규 상장·종목명·시장 변경, 폐지(추정) |
| 평일 18:30 | `ls.daily_price`, `ls.investor_flow` **최근 14일** (`lookback_days`) | 워커 2개가 동시에 약 50분. 종목당 호출 1번이라 하루치와 같고, 꺼졌던 날·실패·늦은 정정을 메움 (확정 시각은 확인 필요) |
| 평일 20:30 | DB 백업 | `pg_dump` → GCS. 수집 뒤, 종료 전 |
| 평일 21:00 | `collector.retry_failures` | 미해결 실패 재수집 |
| 매일 21:30 | VM 종료 (GCP) | 워커는 하던 작업까지 하고 멈춤. 남은 작업은 큐에 남아 다음 날 이어서 |
| 매일 04:00 | 데이터 디스크 스냅샷 (GCP) | VM 밖에서 찍혀 꺼져 있어도 됨 |

**꺼져 있을 때 접속**: Mac에서 `gcloud compute instances start finminer-dev --zone asia-northeast3-c`. 그날 21:30에 다시 꺼진다.

**며칠 꺼져 있었으면**: 다음 수집이 최근 14일을 받으므로 2주 안의 공백은 자동으로 메워진다. 더 길면 손으로:
`scripts/enqueue.sh ls.investor_flow --target-date today --params '{"lookback_days": 60}'`

**긴 백필을 돌릴 때**: 21:30에 끊기지 않게 일정을 잠시 뺀다. `infra/__main__.py`에서 VM의 `resource_policies` 줄을 주석 처리하고 `pulumi up` → 백필 → 다시 되돌리고 `pulumi up`. 끊겨도 작업은 잃지 않지만(큐에 남음) 처리 중이던 종목은 처음부터 다시 한다.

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
| `event` | `job_start`, `job_done`(`status`, `duration_ms`, `total_count`, `success_count`), `job_gave_up`, `ls_retry`(`tr_cd`, `retry_attempt`, `delay_sec`), `ls_retry_exhausted`, `target_failed`(`stock_code`, `error_code`), `price_anomaly`(`stock_code`, `count`. OHLC 불일치, 종목마다 한 줄), `sum_mismatch`(`kind`, `stock_code`, `count`, `first_date`, `last_date`, `max_diff`. 종목마다 한 줄), `redis_error`(`delay_sec`, `count`)·`redis_recovered`, `fatal`(비정상 종료), `enqueued`, `backfill_enqueued` |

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
-- 최근 실행
SELECT job_name, target_date, status, total_count, success_count, finished_at - started_at AS took
FROM collection_run ORDER BY id DESC LIMIT 20;
-- 미해결 실패
SELECT r.job_name, f.target_key, f.error_code, f.retry_count, f.created_at
FROM collection_failure f JOIN collection_run r ON r.id = f.run_id
WHERE f.resolved_at IS NULL ORDER BY f.id DESC LIMIT 50;
```

DB는 Mac에서 IAP 터널로 본다: `gcloud compute ssh finminer-dev --tunnel-through-iap -- -L 15432:localhost:5432 -N` → `localhost:15432`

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
