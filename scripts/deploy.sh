#!/usr/bin/env bash
# 서버 배포 (#41). 서버의 저장소 루트에서 실행:
#
#   scripts/deploy.sh            # 전부 (수집기 + API·웹)
#   scripts/deploy.sh app        # API·웹·gateway만. 수집기는 건드리지 않는다 (긴 백필 중에도 안전, #120)
#   scripts/deploy.sh collector  # 수집기만
#
# 1) main 최신으로 (작업 트리가 깨끗할 때만). pull로 이 스크립트가 바뀌었으면 새 버전으로 다시 실행 (#95)
# 2) postgres·redis 기동, 정상(healthy)까지 대기
# 3) Flyway로 스키마 적용 (공통: 수집기·API 모두 이 스키마를 쓴다)
# 4) 대상에 따라 수집기 이미지 빌드·워커 재시작 / API·웹 빌드·재시작·gateway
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
    all|app|collector) ;;
    *)
      echo "사용: scripts/deploy.sh [all|app|collector]  (기본 all)" >&2
      echo "  app: API·웹·gateway만 (수집기 그대로) / collector: 수집기만" >&2
      exit 2
      ;;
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
  mkdir -p logs/collector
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

  step "스키마 적용 (Flyway)"
  docker compose --profile migrate run --rm flyway

  if [ "$target" = "app" ]; then
    step "수집기: 건너뜀 (배포 대상 app)"
  else
    step "수집기 빌드·재시작"
    docker compose --profile collector build collector
    docker compose --profile collector up -d --wait collector
  fi

  web_dir="${WEB_SRC_DIR:-$root/../finminer-web}"
  if [ "$target" = "collector" ]; then
    step "웹·API: 건너뜀 (배포 대상 collector)"
  elif [ -d "$web_dir/.git" ] && [ -f "$web_dir/Dockerfile" ]; then
    step "웹·API (#109)"
    git -C "$web_dir" pull --ff-only
    git -C "$web_dir" log --oneline -1
    export WEB_SRC_DIR="$web_dir"
    docker compose --profile app build api web
    docker compose --profile app up -d --wait api web
    # Caddyfile은 파일 마운트라 바뀌어도 Caddy가 다시 읽지 않는다. 매번 새로 띄운다 (몇 초)
    docker compose --profile app up -d --wait --force-recreate gateway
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
  docker compose --profile collector --profile app ps
  if [ "$target" != "app" ]; then
    docker compose --profile collector logs --tail 20 collector
  fi
  echo
  echo "배포 완료 ($target): $(git rev-parse --short HEAD)"
}

main "$@"
