#!/usr/bin/env bash
# 서버 배포 (#41). 서버의 저장소 루트에서 실행: scripts/deploy.sh
#
# 1) main 최신으로 (작업 트리가 깨끗할 때만)
# 2) postgres·redis 기동, 정상(healthy)까지 대기
# 3) Flyway로 스키마 적용
# 4) 수집기 이미지 빌드, 워커 재시작
#
# 데이터 볼륨은 건드리지 않는다 (down -v, volume rm 금지).
set -euo pipefail

# git pull로 이 파일이 바뀌어도 이미 읽은 내용으로 끝까지 돌도록 전부 함수 안에 둔다
main() {
  root="$(git rev-parse --show-toplevel)"
  cd "$root"

  step() { printf '\n== %s\n' "$1"; }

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
  git pull --ff-only
  git log --oneline -1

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
  echo "logs/collector (uid ${HOST_UID})"

  step "postgres·redis"
  docker compose up -d --wait postgres redis

  step "스키마 적용 (Flyway)"
  docker compose --profile migrate run --rm flyway

  step "수집기 빌드·재시작"
  docker compose --profile collector build collector
  docker compose --profile collector up -d --wait collector

  step "상태"
  docker compose --profile collector ps
  docker compose --profile collector logs --tail 20 collector
  echo
  echo "배포 완료: $(git rev-parse --short HEAD)"
}

main "$@"
