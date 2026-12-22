#!/usr/bin/env bash
# 작업을 큐에 넣는다 (#41). cron에서 쓰고, 손으로 넣을 때도 같다.
# 실제 수집은 상시 떠 있는 collector 워커가 한다. 이 스크립트는 넣기만 하고 바로 끝난다.
#
#   scripts/enqueue.sh ls.stock_master --target-date today
#   scripts/enqueue.sh ls.investor_flow --target-date today
#   scripts/enqueue.sh collector.retry_failures
#   scripts/enqueue.sh backfill ls.investor_flow ls.daily_price --to today
#
# 'today'는 KST 오늘 날짜로 바꾼다. 결과는 $FINMINER_LOG_DIR/enqueue.log (기본 ~/app/logs)에 JSON 한 줄로 남긴다.
set -uo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
log_dir="${FINMINER_LOG_DIR:-$HOME/app/logs}"
mkdir -p "$log_dir"
today="$(TZ=Asia/Seoul date +%F)"

if [ $# -lt 1 ]; then
  echo "사용: scripts/enqueue.sh <작업종류 | backfill 작업종류> [옵션]" >&2
  exit 2
fi

args=()
for a in "$@"; do
  [ "$a" = "today" ] && a="$today"
  args+=("$a")
done
if [ "${args[0]}" = "backfill" ]; then
  command=("${args[@]}")
else
  command=(enqueue "${args[@]}")
fi

cd "$root"
mkdir -p logs/collector
export HOST_UID HOST_GID
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
err_file="$(mktemp)"
trap 'rm -f "$err_file"' EXIT
output="$(docker compose --profile collector run --rm --no-deps -T collector "${command[@]}" 2>"$err_file")"
status=$?

# 성공이면 결과(메시지 id 등), 실패면 오류의 마지막 줄을 남긴다. 따옴표·역슬래시는 JSON이 깨지지 않게 이스케이프
if [ $status -eq 0 ]; then
  last="$(printf '%s' "$output" | tail -n 1)"
else
  last="$(grep -v -e '^ *Container ' -e '^[[:space:]]*$' "$err_file" | tail -n 1)"
fi
last="$(printf '%s' "$last" | sed 's/\\/\\\\/g; s/"/\\"/g')"
printf '{"ts":"%s","event":"cron_enqueue","command":"%s","exit":%d,"result":"%s"}\n' \
  "$(TZ=Asia/Seoul date +%FT%T%z)" "${command[*]}" "$status" "$last" >> "$log_dir/enqueue.log"

if [ $status -ne 0 ]; then
  cat "$err_file" >&2
else
  printf '%s\n' "$(printf '%s' "$output" | tail -n 1)"
fi
exit $status
