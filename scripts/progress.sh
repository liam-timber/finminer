#!/usr/bin/env bash
# 수집 진행 상황을 한 번에 본다 (#95). 서버의 저장소 루트에서: scripts/progress.sh
# 조회만 하므로 수집에 영향이 없다. 비밀 값은 출력하지 않는다.
set -uo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"

psql_q() {
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -X -q -P pager=off'
}

echo "== 작업 실행 (최근 24시간, 종류·상태별)"
psql_q <<'SQL'
SELECT job_name, status, count(*), max(finished_at) AS last_finished
FROM collection_run WHERE started_at > now() - interval '24 hours'
GROUP BY 1, 2 ORDER BY 1, 2;
SQL

echo "== 최근 1시간 처리 수·평균 소요(초)"
psql_q <<'SQL'
SELECT job_name, count(*) AS done_1h, round(avg(extract(epoch FROM finished_at - started_at))) AS avg_sec
FROM collection_run WHERE status = 'SUCCESS' AND finished_at > now() - interval '1 hour'
GROUP BY 1 ORDER BY 1;
SQL

echo "== 지금 처리 중"
psql_q <<'SQL'
SELECT job_name, params->'stock_codes'->>0 AS first_code, started_at, now() - started_at AS running_for
FROM collection_run WHERE status = 'RUNNING' ORDER BY started_at;
SQL

echo "== 큐 (lag = 아직 안 꺼낸 작업, pending = 처리 중). job:collect 우선, job:backfill은 비었을 때만 (#123)"
for stream in job:collect job:backfill; do
  echo "-- $stream"
  docker compose exec -T redis sh -c "redis-cli -a \"\$REDIS_PASSWORD\" --no-auth-warning XINFO GROUPS $stream 2>/dev/null" \
    | grep -A1 -E '^(pending|lag)$' | grep -v -- '--' | paste - -
  echo "지연(재시도 대기): $(docker compose exec -T redis sh -c "redis-cli -a \"\$REDIS_PASSWORD\" --no-auth-warning ZCARD $stream:delayed")"
done

echo "== 미해결 실패 (종류·오류별)"
psql_q <<'SQL'
SELECT r.job_name, f.error_code, count(*), max(f.created_at) AS last
FROM collection_failure f JOIN collection_run r ON r.id = f.run_id
WHERE f.resolved_at IS NULL GROUP BY 1, 2 ORDER BY 3 DESC;
SQL

echo "== 오늘 오류 로그 (마지막 5개, 없으면 정상)"
today="$(TZ=Asia/Seoul date +%F)"
grep -h -E '"level": "ERROR"|"event": "(target_failed|fatal|redis_error|ls_retry_exhausted)"' \
  logs/collector/*/"$today".log 2>/dev/null | tail -5 | cut -c1-220

echo "== 워커"
for c in $(docker compose --profile collector ps -q collector); do
  docker inspect "$c" --format '{{.Name}} {{.State.Status}} restarts={{.RestartCount}} started={{.State.StartedAt}}'
done
echo "== 데이터 디스크"
df -h /mnt/data 2>/dev/null | tail -1 || true
