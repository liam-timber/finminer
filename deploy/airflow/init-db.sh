#!/usr/bin/env bash
# Airflow 메타DB 준비 (#203). compose의 airflow-db-init이 postgres 관리자 계정으로 실행한다 (여러 번 돌려도 같음).
#   airflow 계정(비밀번호 = AIRFLOW_DB_PASSWORD)과 airflow DB를 만든다. finminer DB와는 분리
set -euo pipefail
: "${AIRFLOW_DB_PASSWORD:?AIRFLOW_DB_PASSWORD를 .env에 넣으세요}"
export PGPASSWORD="$POSTGRES_PASSWORD"
PSQL=(psql -v ON_ERROR_STOP=1 -h postgres -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q)

# 비밀번호는 psql 변수(:'pw')로 넘겨 SQL 문자열에 직접 넣지 않는다
"${PSQL[@]}" -v pw="$AIRFLOW_DB_PASSWORD" <<'SQL'
SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'airflow') AS need_role \gset
\if :need_role
  CREATE ROLE airflow LOGIN PASSWORD :'pw';
\else
  ALTER ROLE airflow PASSWORD :'pw';
\endif
SELECT NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'airflow') AS need_db \gset
\if :need_db
  CREATE DATABASE airflow OWNER airflow;
\endif
SQL
echo "airflow 메타DB 준비 완료"
