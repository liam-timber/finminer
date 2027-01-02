# Airflow 정리 (#203, #207)

수집 예약을 cron에서 Airflow로 옮긴 구조를 공부·운영용으로 정리한다. 배포·전환 절차는 [deploy.md](deploy.md)의 "Airflow" 절.

## 1. 한 줄 요약

**Airflow는 "언제, 어떤 순서로 작업을 넣을지"만 정하는 관리자이고, 실제 수집은 전과 똑같이 워커가 한다.**

```
[전]  cron ──(시각이 되면)──→ enqueue.sh ──→ Redis 큐 ──→ 워커 3개 ──→ DB
[후]  Airflow ──(시각 + 앞 작업이 끝나면)──→ 큐에 넣기 ──→ Redis 큐 ──→ 워커 3개 ──→ DB
          └──(1분마다 DB의 실행 기록을 보며 끝났는지 확인)──┘
```

바뀐 건 맨 앞의 "넣는 주체"뿐이다. 큐·워커·수집 코드·호출 한도·예산·재시도는 그대로다.

## 2. 왜 바꿨나

| cron의 한계 | Airflow에서는 |
|---|---|
| 순서를 시각으로 짐작함 (일봉이 늦게 끝나도 20:40이면 배당 시작) | 앞 작업이 **실제로 끝나야** 다음 시작 |
| 작업이 실패해도 모름 | 화면에 빨간색, 실행 이력이 남음 |
| 전체 흐름이 cron 줄과 작업의 `then`에 흩어짐 | DAG 파일 하나에 그림처럼 정리 |
| 다시 돌리려면 명령을 직접 침 | 화면에서 버튼으로 다시 실행 |

## 3. 핵심 용어

| 용어 | 뜻 | finminer에서 |
|---|---|---|
| **DAG** | 작업들과 순서를 적은 흐름도 (Python 파일 하나). Directed Acyclic Graph: 방향이 있고 되돌아가는 고리가 없음 | `finminer_morning`, `finminer_evening`, `finminer_retry`, `finminer_healthcheck` |
| **Task (작업)** | DAG 안의 한 단계 | 수집 작업마다 `enqueue`(큐에 넣기)와 `wait`(기다리기) 두 개 |
| **Task Group** | 작업 몇 개를 묶은 것 | 수집 작업 하나 = 그룹 하나 (예: `ls_daily_price` 안에 `enqueue`·`wait`) |
| **Sensor (센서)** | 조건이 될 때까지 기다리는 작업 | `wait`: 1분마다 `collection_run`을 보고 SUCCESS면 통과 |
| **Schedule (예약)** | 언제 돌릴지. cron 문법 그대로 | `30 7 * * 1-5` (평일 07:30, KST) |
| **DAG Run (실행)** | DAG가 한 번 돈 것 | `scheduled__2027-01-01T...` |
| **logical date** | 그 실행이 "어느 날 분"인지 | KST 날짜로 바꿔 작업의 `target_date`에 넣음 (cron `--target-date today`와 같게) |
| **catchup** | 꺼져 있던 동안 놓친 실행을 몰아서 돌릴지 | `False`: 몰아서 안 돌림 (일봉 등이 매일 최근 14일을 다시 받아서) |
| **pause / unpause** | DAG 끄기 / 켜기 | 새 DAG는 꺼진 채 생기고, 켜야 예약대로 돈다 |

## 4. 작업 상태 (화면 색)

| 상태 | 뜻 |
|---|---|
| `success` (초록) | 끝남 |
| `running` (연두) | 실행 중 |
| `up_for_reschedule` (하늘색) | **센서가 기다리는 중.** 1분 뒤 다시 확인. 정상 |
| `failed` (빨강) | 실패 (워커가 재시도를 다 쓰고 최종 실패) |
| `skipped` (분홍) | 건너뜀 (DART 예산 미룸처럼 2시간 안에 안 끝난 경우, 실패 아님) |
| `upstream_failed` (주황) | 앞 작업이 실패해서 시작하지 않음 |

## 5. 구성 요소 (컨테이너 4개)

| 컨테이너 | 하는 일 | 비유 |
|---|---|---|
| `airflow-dag-processor` | `airflow/dags/` 파일을 읽어 DAG를 이해함 | 작업 지시서를 읽는 사람 |
| `airflow-scheduler` | 시각이 되면 실행을 만들고 순서대로 작업을 돌림 (LocalExecutor, 동시 4개) | 현장 반장 |
| `airflow-triggerer` | 오래 기다리는 작업을 모아 처리 | 대기 담당 |
| `airflow-apiserver` | 화면과 API (`127.0.0.1:8089`) | 상황판 |
| 메타DB | Airflow 자체 기록 (실행 이력, 작업 상태). 같은 PostgreSQL 안의 `airflow` DB | 업무 일지 |

finminer 데이터(`finminer` DB)와 Airflow 기록(`airflow` DB)은 같은 PostgreSQL 안에 있지만 DB와 계정이 분리돼 있다. Airflow 전체 메모리는 약 1GB (서버 실측, 상한은 컨테이너마다).

## 6. 작업 하나가 도는 순서 (일봉 예시)

1. 18:30 scheduler가 `finminer_evening` 실행을 만든다
2. `ls_daily_price.enqueue`가 Redis `job:collect`에 작업(JSON, 수집기 `enqueue.sh`와 같은 형식)을 넣고 **작업 ID**를 기억한다
3. 워커가 큐에서 꺼내 LS를 부르며 일봉을 받는다. `collection_run`에 그 작업 ID로 RUNNING 기록을 남긴다
4. `ls_daily_price.wait`가 1분마다 DB에서 그 작업 ID의 **마지막** 기록을 본다
   - RUNNING, RETRYING(재시도 예정), DEFERRED(예산 초과로 미룸), 기록 없음 → 기다림 (`up_for_reschedule`)
   - SUCCESS → 통과 → 다음 작업(수정 계수·달력)이 시작
   - FAILED → 실패 (워커가 이미 재시도를 다 썼으므로 Airflow는 다시 돌리지 않음)
5. 모든 작업이 끝나면 DAG 실행이 `success`

작업 ID(`collection_run.job_id`)와 상태 RETRYING·DEFERRED는 #203(V13)에서 추가했다. 같은 작업의 재시도·미룸은 같은 ID로 기록이 쌓이고, 마지막 기록이 현재 상태다.

## 7. DAG 3개

```
finminer_morning (평일 07:30)
  종목 마스터 → DART 회사 매핑
  공휴일 → 거래일 달력

finminer_evening (평일 18:30, 22:45까지)
  [주식시세, 일봉] → 수정 계수 ──────────┐
   일봉 → 거래일 달력 → 배당 ─────────────┴→ 수정주가·총수익 (calc.price_adjusted)
   수급, 지수 (나란히)
   공시 목록 → 재무제표 (DART, 예산이 차면 건너뜀)

finminer_retry (평일 21:00)
  실패 재수집 (저녁 DAG 끝에 붙이면 앞 작업 실패가 가려져 따로 둠)
```

- 수정 계수는 주식시세(코넥스 이전상장일 판단, #185)와 일봉(기준가) 뒤, 배당은 달력(배당락일) 뒤, 수정주가는 수정 계수와 배당 뒤
- 센서 제한은 3시간. DART 공시·재무는 2시간 안에 안 끝나면 실패가 아니라 건너뜀 (작업은 큐에 남아 다음 날 이어서 돈다)
- 코드: `airflow/dags/finminer_*.py` (예약·순서), `airflow/dags/finminer_dags/tasks.py` (넣기 + 기다리기 묶음), `airflow/dags/finminer_dags/jobs.py` (큐에 넣기, 실행 기록 읽기)

## 8. cron에 남은 것

| 시각 | 작업 | 남긴 이유 |
|---|---|---|
| 평일 06:30 | 수집기 로그 90일 정리 | 서버 파일 정리 |
| 평일 06:35 | Airflow 로그 90일 정리 | 서버 파일 정리 |
| 평일 20:30 | DB 백업 | **Airflow가 멈춰도 백업은 돌아야 함** |

전체는 `deploy/crontab.airflow.example`.

## 9. 알아 둘 동작

- **DAG를 켜는 순간 가장 최근에 지난 예약 한 번이 바로 돈다.** Airflow는 DAG마다 "다음 예약 시각"을 기억하는데, 처음 켤 때 그 값이 이미 지난 시각이면 그 실행을 한 번 돌린다. 전환 날(2027-01-02, 토요일) DAG를 켜자 금요일 분 실행이 돈 이유. 돌고 나면 다음 예약으로 넘어가 다시 돌지 않는다
- **VM을 매일 23:00에 끄고 06:00에 켜도 예전 실행이 다시 돌지 않는다.** 23:00~06:00과 주말에는 예약이 없어 놓치는 예약이 없기 때문. 06:00에 켜지면 07:30 아침 DAG부터 평소대로 (월요일 아침 실측 확인 필요)
- **예약 시각에 VM이 꺼져 있었으면** (예: 고장으로 09:00에 켜짐) 켜지자마자 놓친 실행을 한 번 늦게 돌린다. 며칠을 놓쳐도 가장 최근 한 번만 (catchup 없음)
- **23:00에 저녁 DAG가 아직 돌고 있으면** (평소에는 20:30 전후 완료) 실행은 "실행 중"으로 남았다가 다음 날 실행 시간 제한(4시간 15분)을 넘겨 실패 처리된다. 큐에 남은 작업은 워커가 다음 날 이어서 처리해 데이터는 빠지지 않는다
- **Airflow가 멈춰도 수집이 망가지지 않는다.** 새 작업을 넣을 주체가 없어질 뿐, 이미 큐에 든 작업은 워커가 처리한다. 급하면 `scripts/enqueue.sh`로 손으로 넣는다
- **화면에서 작업을 다시 실행(Clear)하면** 그 작업이 큐에 다시 들어간다. 수집은 멱등이라 안전하다
- **DAG 파일을 고치면** `git pull`만으로 반영된다 (dag-processor가 몇 분 안에 다시 읽음, 바로 반영하려면 `airflow dags reserialize`). 컨테이너 설정(`compose.yaml`)을 고쳤을 때만 `scripts/deploy.sh airflow`

## 10. 백필과의 관계

- 재무 백필(#17)처럼 한 번만 하는 큰 작업은 **DAG 밖**이다. 지금처럼 `scripts/enqueue.sh backfill ...`로 넣으면 백필 큐(`job:backfill`)에 들어가 워커가 처리한다
- 워커는 작업 하나를 끝낼 때마다 매일 수집 큐(`job:collect`)를 먼저 본다 (#123). DAG가 넣은 작업이 백필보다 먼저 처리된다
- DART 백필 예산(하루 16,000건)이 차면 남은 백필 작업은 다음 날 06:10으로 미뤄진다. Airflow와 상관없이 전과 같다

## 11. 자주 쓰는 명령 (서버)

```bash
A="docker compose exec -T airflow-scheduler airflow"

$A dags list                          # DAG 목록, 켜짐/꺼짐
$A dags list-runs finminer_evening    # 실행 이력과 상태
$A dags trigger finminer_evening      # 지금 한 번 손으로 실행
$A dags pause finminer_evening        # 끄기
$A dags unpause finminer_evening      # 켜기
$A dags list-import-errors            # DAG 파일 오류
scripts/progress.sh                   # 워커 쪽 실제 처리 상황 (전과 같음)

# 한 실행의 작업별 상태
RUN=$($A dags list-runs finminer_evening -o json 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin)[0]["run_id"])')
$A tasks states-for-dag-run finminer_evening "$RUN" -o plain
```

- **화면** (Mac): `gcloud compute ssh finminer-dev --zone asia-northeast3-c --tunnel-through-iap -- -L 8089:localhost:8089 -N` → `http://localhost:8089` (계정 admin, 비밀번호는 서버 `.env`의 `AIRFLOW_ADMIN_PASSWORD`)
- **작업 로그**: 서버 `logs/airflow/dag_id=.../run_id=.../task_id=.../attempt=1.log`. `enqueue` 로그에 "큐에 넣음 ... job_id=..."가 찍힌다. 그 job_id로 `collection_run`과 수집기 로그(`logs/collector/<작업>/<날짜>.log`)를 찾을 수 있다

## 12. 문제가 생기면

| 증상 | 볼 곳 |
|---|---|
| 작업이 계속 `up_for_reschedule` | `scripts/progress.sh`의 "지금 처리 중"에 그 작업이 있는지 (워커가 처리 중이면 정상). 큐 `lag`에 남아 있으면 워커가 다른 작업 중 |
| 작업이 `failed` | 그 `wait` 로그의 오류 메시지 → 같은 job_id의 수집기 로그 |
| DAG가 목록에 없음 | `airflow dags list-import-errors`, dag-processor 로그 |
| 컨테이너가 unhealthy | `docker inspect <컨테이너> --format '{{json .State.Health}}'` (#205: 상태 검사 시간 초과) |
| 전부 되돌리기 | DAG 3개 `pause`, `crontab /tmp/crontab.before` (전환 전 cron) |

## 13. 공부 순서

1. 화면에서 `finminer_evening`의 Graph를 열고 7번 그림과 맞춰 본다
2. 작업 하나(예: `ls_daily_price.enqueue`)를 눌러 Log에서 "큐에 넣음 ... job_id=..."를 찾는다
3. `airflow/dags/finminer_evening.py`를 열어 `>>`(순서) 부분과 Graph를 비교한다
4. Airflow 공식 문서 Core Concepts의 DAGs, Tasks, Sensors, DAG Runs 네 개만 읽는다
