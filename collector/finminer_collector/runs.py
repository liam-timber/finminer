"""collection_run, collection_failure 기록.

- 작업 하나를 실행할 때마다 collection_run 한 행 (RUNNING → SUCCESS / FAILED)
- 종목 단위 실패는 collection_failure에 쌓고, 미해결(resolved_at IS NULL)만 다시 수집한다
"""

from datetime import date
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


def start_run(conn: psycopg.Connection, job_name: str, target_date: date | None, params: dict[str, Any]) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO collection_run (job_name, target_date, params, status)
            VALUES (%s, %s, %s, 'RUNNING') RETURNING id
            """,
            (job_name, target_date, Jsonb(params)),
        )
        row = cur.fetchone()
        assert row is not None
        return int(row[0])


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    *,
    status: str,
    total_count: int | None = None,
    success_count: int | None = None,
    error_message: str | None = None,
) -> None:
    if status not in ("SUCCESS", "FAILED"):
        raise ValueError(status)
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE collection_run
            SET status = %s, total_count = %s, success_count = %s, error_message = %s, finished_at = now()
            WHERE id = %s
            """,
            (status, total_count, success_count, error_message, run_id),
        )


def record_failure(
    conn: psycopg.Connection,
    run_id: int,
    target_key: str,
    *,
    tr_id: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    retry_count: int = 0,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO collection_failure (run_id, target_key, tr_id, error_code, error_message, retry_count)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (run_id, target_key, tr_id, error_code, error_message, retry_count),
        )

