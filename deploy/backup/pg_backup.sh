#!/usr/bin/env bash
# DB 백업 (#41, #194). cron이 평일 20:30에 실행한다 (deploy/crontab.example).
#   pg_dump(-Fc) → 데이터 디스크 /mnt/data/backup → GCS 버킷 → 로컬은 최근 것만 남긴다
#
# - GCS 버킷(infra/ finminer-backup-bucket)은 30일 보관. VM 계정은 올리기·읽기만 되고 지우기는 안 된다
# - 로컬 덤프는 만든 지 30시간(-mmin +1800)이 넘은 파일을 지운다 → 어제·오늘 2개 (복구는 GCS에서도 된다).
#   24시간(-mtime +0)으로 하면 매일 같은 시각에 만든 어제 덤프가 경계에 걸려 같이 지워질 수 있다
#   (#194 전에는 +3이라 4개가 남아 데이터 디스크 4.5GB를 차지했다)
# - 파생 테이블(daily_price_adjusted 등)도 그대로 덤프한다. 복구 뒤 재계산 단계를 따로 두지 않으려고
# - 버킷을 바꾸려면 환경 변수 BACKUP_GCS_BUCKET (비밀 값 아님)
set -euo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:/snap/bin"

BUCKET="${BACKUP_GCS_BUCKET:-finminer-backup-bucket}"
PROJECT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
LOCAL_DIR="${BACKUP_LOCAL_DIR:-/mnt/data/backup}"
TS=$(date +%Y%m%d-%H%M%S)
OUT="$LOCAL_DIR/finminer-$TS.dump"

cd "$PROJECT_DIR"
mkdir -p "$LOCAL_DIR"

docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$OUT"
test -s "$OUT"

gcloud storage cp "$OUT" "gs://$BUCKET/pg/$(basename "$OUT")"

# GCS에 올린 뒤에만 지운다 (위에서 실패하면 set -e로 여기까지 오지 않음)
find "$LOCAL_DIR" -name 'finminer-*.dump' -mmin +1800 -delete
echo "$(date '+%F %T') OK $OUT ($(du -h "$OUT" | cut -f1))"
