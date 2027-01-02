#!/usr/bin/env bash
# 서버 배포 (#41). 서버의 저장소 루트에서 실행:
#
#   scripts/deploy.sh            # 전부 (수집기 + API·웹)
#   scripts/deploy.sh app        # API·웹·gateway만. 수집기는 건드리지 않는다 (긴 백필 중에도 안전, #120)
#   scripts/deploy.sh api        # API·gateway만 (#188)
#   scripts/deploy.sh web        # 웹·gateway만. Flyway도 건너뛴다 (웹은 DB를 쓰지 않음, #188)
#   scripts/deploy.sh collector  # 수집기만
#   scripts/deploy.sh airflow    # Airflow만 (#203): 메타DB 준비 → 스키마 → 4개 컨테이너. 수집기·API는 그대로
#
# 1) main 최신으로 (작업 트리가 깨끗할 때만). pull로 이 스크립트가 바뀌었으면 새 버전으로 다시 실행 (#95)
# 2) postgres·redis 기동, 정상(healthy)까지 대기
# 3) Flyway로 스키마 적용 (수집기·API가 이 스키마를 쓴다. web 대상은 건너뜀)
# 4) 대상에 따라 수집기 이미지 빌드·워커 재시작 / API·웹 중 대상만 빌드·재시작 → gateway
# 5) 빌드가 남긴 것 정리 (#156): 이름표 없는 옛 이미지, 빌드 캐시는 최근 2GB만 (다음 빌드가 느려지지 않게).
#    배포마다 루트 디스크(/var/lib/containerd)에 쌓였다 (12/28 빌드 캐시 6.3GB)
#
# 데이터 볼륨은 건드리지 않는다 (down -v, volume rm, prune --volumes 금지).
set -euo pipefail

# 전부 함수 안에 둬서 bash가 파일을 끝까지 읽은 뒤 실행한다 (실행 중에 파일이 바뀌어도 섞이지 않게).
# 그 대신 pull로 이 파일이 바뀌면 새 버전으로 다시 실행한다. 예전 스크립트 + 새 compose 조합을 막기 위해 (#95)
main() {
  target="${1:-all}"
  case "$target" in
    all|app|api|web|collector|airflow) ;;
    *)
      echo "사용: scripts/deploy.sh [all|app|api|web|collector|airflow]  (기본 all)" >&2
      echo "  app: API·웹·gateway (수집기 그대로) / api: API·gateway / web: 웹·gateway (Flyway 없음) / collector: 수집기만" >&2
      echo "  airflow: Airflow만 (#203, 수집기·API 그대로)" >&2
      exit 2
      ;;
  esac
  # API·웹 중 이번에 빌드·재시작할 서비스
  case "$target" in
    all|app) app_services="api web" ;;
    api) app_services="api" ;;
    web) app_services="web" ;;
    *) app_services="" ;;
  esac
  root="$(git rev-parse --show-toplevel)"
  cd "$root"

  step() { printf '\n== %s\n' "$1"; }
  echo "배포 대상: $target"

  step "코드 확인"
  branch="$(git branch --show-current)"
  if [ "$branch" != "main" ]; then
    echo "main 브랜치에서만 배포합니다 (지금: $branch)" >&2
    exit 1
  fi
  if [ -n "$(git status --porcelain)" ]; then
    echo "작업 트리에 바뀐 파일이 있습니다. 정리한 뒤 다시 실행하세요:" >&2
    git status --short >&2
    exit 1
  fi
  before="$(git rev-parse HEAD:scripts/deploy.sh)"
  git pull --ff-only
  git log --oneline -1
  after="$(git rev-parse HEAD:scripts/deploy.sh)"
  if [ "$before" != "$after" ] && [ "${FINMINER_DEPLOY_REEXEC:-}" != "1" ]; then
    echo "deploy.sh가 바뀌었습니다. 새 버전으로 다시 실행합니다"
    FINMINER_DEPLOY_REEXEC=1 exec "$root/scripts/deploy.sh" "$@"
  fi

  step ".env 키 확인 (값은 출력하지 않음)"
  [ -f .env ] || { echo ".env가 없습니다" >&2; exit 1; }
  [ "$(stat -c %a .env 2>/dev/null || stat -f %Lp .env)" = "600" ] || echo "경고: .env 권한이 600이 아닙니다 (chmod 600 .env)"
  scripts/check-env.sh

  step "로그 폴더"
  # 없으면 Docker가 root 소유로 만들어 컨테이너(서버 계정 uid)가 쓰지 못한다
  mkdir -p logs/collector logs/airflow
  export HOST_UID HOST_GID
  HOST_UID="$(id -u)"
  HOST_GID="$(id -g)"
  not_mine="$(find logs ! -user "$HOST_UID" -print -quit)"
  if [ -n "$not_mine" ] || [ ! -w logs/collector ]; then
    echo "logs 아래에 지금 계정($(id -un))이 쓸 수 없는 폴더·파일이 있습니다: ${not_mine:-logs/collector}" >&2
    echo "  고치기: sudo chown -R $(id -un):$(id -gn) logs   그다음 다시 배포" >&2
    exit 1
  fi
  echo "logs/collector (uid ${HOST_UID})"

  step "postgres·redis"
  docker compose up -d --wait postgres redis

  if [ "$target" = "web" ]; then
    step "스키마 적용: 건너뜀 (배포 대상 web)"
  else
    step "스키마 적용 (Flyway)"
    docker compose --profile migrate run --rm flyway
  fi

  if [ "$target" = "airflow" ]; then
    step "Airflow (#203)"
    for key in AIRFLOW_DB_PASSWORD AIRFLOW_JWT_SECRET AIRFLOW_FERNET_KEY AIRFLOW_ADMIN_PASSWORD; do
      if ! grep -qE "^${key}=.+" .env; then
        echo ".env에 ${key} 값이 없습니다 (.env.example의 Airflow 설명 참고)" >&2
        exit 1
      fi
    done
    # airflow-db-init(계정·DB) → airflow-init(메타DB 스키마·관리자) → 4개 컨테이너. 앞의 둘은 한 번 돌고 끝난다.
    # Airflow 이미지만 받고 Airflow 서비스만 올린다: 프로필 전체를 pull하면 postgres:17도 새로 받아
    # DB 컨테이너가 다시 만들어졌다 (#205). postgres·redis는 이미 떠 있으면 그대로 둔다
    airflow_services="airflow-db-init airflow-init airflow-apiserver airflow-scheduler airflow-dag-processor airflow-triggerer"
    docker compose --profile airflow pull --quiet airflow-scheduler
    # shellcheck disable=SC2086
    docker compose --profile airflow up -d $airflow_services
    healthy=0
    for _ in $(seq 1 72); do
      healthy="$(docker compose --profile airflow ps --format '{{.Service}} {{.Health}}' | grep -c '^airflow-.* healthy$' || true)"
      [ "$healthy" -ge 4 ] && break
      sleep 5
    done
    docker compose --profile airflow ps --format 'table {{.Service}}\t{{.Status}}'
    if [ "$healthy" -lt 4 ]; then
      echo "Airflow 컨테이너가 6분 안에 모두 healthy가 되지 않았습니다: docker compose --profile airflow logs --tail 50" >&2
      exit 1
    fi
  fi

  if [ "$target" != "all" ] && [ "$target" != "collector" ]; then
    step "수집기: 건너뜀 (배포 대상 $target)"
  else
    step "수집기 빌드·재시작"
    docker compose --profile collector build collector
    docker compose --profile collector up -d --wait collector
  fi

  web_dir="${WEB_SRC_DIR:-$root/../finminer-web}"
  if [ -z "$app_services" ]; then
    step "웹·API: 건너뜀 (배포 대상 $target)"
  elif [ -d "$web_dir/.git" ] && [ -f "$web_dir/Dockerfile" ]; then
    step "웹·API: $app_services (#109, #188)"
    if [ "$target" != "api" ]; then
      git -C "$web_dir" pull --ff-only
      git -C "$web_dir" log --oneline -1
    fi
    export WEB_SRC_DIR="$web_dir"   # compose가 web 빌드 경로를 읽는다 (api만 빌드해도 compose 파일 해석에 필요)
    # shellcheck disable=SC2086  # 서비스 이름 여러 개를 나눠 넘긴다
    docker compose --profile app build $app_services
    # shellcheck disable=SC2086
    docker compose --profile app up -d --wait $app_services
    # Caddyfile은 파일 마운트라 바뀌어도 Caddy가 다시 읽지 않는다. 매번 새로 띄운다 (몇 초).
    # --no-deps: gateway의 depends_on(api·web)까지 다시 만들지 않게 (#188). 처음 배포라 없으면 위에서 이미 띄움
    docker compose --profile app up -d --wait --no-deps --force-recreate gateway
    echo "gateway 확인: $(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${GATEWAY_PORT:-8088}/healthz")"
  else
    step "웹·API (#109)"
    echo "finminer-web이 없거나 Dockerfile이 없어 웹·API는 건너뜀: $web_dir (docs/deploy.md 웹 배포)"
  fi

  step "정리 (#156)"
  # 볼륨은 건드리지 않는다: image prune(이름표 없는 이미지만)과 builder prune(빌드 캐시)만
  docker image prune -f
  docker builder prune -f --keep-storage 2GB
  df -h / | tail -1

  step "상태"
  docker compose --profile collector --profile app --profile airflow ps
  if [ "$target" = "all" ] || [ "$target" = "collector" ]; then
    docker compose --profile collector logs --tail 20 collector
  fi
  echo
  echo "배포 완료 ($target): $(git rev-parse --short HEAD)"
}

main "$@"
