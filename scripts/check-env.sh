#!/usr/bin/env bash
# .env와 .env.example의 "키 이름"만 비교한다. 값은 출력하지 않는다.
#
# - .env에만 있는 키 → 오류 (exit 1). .env.example에 이름을 추가해야 한다.
# - .env.example에만 있는 키 → 경고. 내 .env에 값을 넣어야 할 수 있다.
# - .env가 없으면 (CI 등) 건너뛴다.
#
# 사용: scripts/check-env.sh   (git pre-commit 훅에서도 실행됨)
set -euo pipefail

root="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
env_file="$root/.env"
example_file="$root/.env.example"

if [ ! -f "$env_file" ]; then
  echo "check-env: .env 없음, 건너뜀"
  exit 0
fi
if [ ! -f "$example_file" ]; then
  echo "check-env: .env.example이 없습니다" >&2
  exit 1
fi

# KEY=값 형식에서 KEY만 뽑는다 (주석·빈 줄·export 접두어 처리). 값 부분은 버린다.
keys() {
  sed -nE 's/^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=.*/\2/p' "$1" | sort -u
}

only_in_env="$(comm -23 <(keys "$env_file") <(keys "$example_file"))"
only_in_example="$(comm -13 <(keys "$env_file") <(keys "$example_file"))"

if [ -n "$only_in_example" ]; then
  echo "check-env: 경고 - .env.example에는 있지만 내 .env에 없는 키 (필요하면 값을 넣으세요):"
  printf '  %s\n' $only_in_example
fi

if [ -n "$only_in_env" ]; then
  echo "check-env: 오류 - .env에만 있고 .env.example에 없는 키:" >&2
  printf '  %s\n' $only_in_env >&2
  echo "  → .env.example에 '키=' (값 없이) 형태로 추가한 뒤 다시 커밋하세요." >&2
  exit 1
fi

echo "check-env: OK (.env 키가 모두 .env.example에 있음)"
