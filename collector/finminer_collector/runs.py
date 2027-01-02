"""collection_run, collection_failure 기록.

- 작업 하나를 실행할 때마다 collection_run 한 행 (RUNNING → SUCCESS / FAILED / RETRYING / DEFERRED, #203)
  FAILED는 최종 실패만. 같은 작업 ID의 재시도·미룸은 job_id가 같은 행으로 쌓이고, 마지막 행이 현재 상태
- 종목 단위 실패는 collection_failure에 쌓고, 미해결(resolved_at IS NULL)만 다시 수집한다
"""

from datetime import date
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


FINISH_STATUSES = ("SUCCESS", "FAILED", "RETRYING", "DEFERRED")


def start_run(conn: psycopg.Connection, job_name: str, target_date: date | None, params: dict[str, Any],
              job_id: str | None = None) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO collection_run (job_name, target_date, params, status, job_id)
            VALUES (%s, %s, %s, 'RUNNING', %s) RETURNING id
            """,
            (job_name, target_date, Jsonb(params), job_id),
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
    if status not in FINISH_STATUSES:
        raise ValueError(status)
    # now()는 트랜잭션 시작 시각이라, 작업 내내 열려 있던 트랜잭션에서 쓰면 시작 직후 시각이 들어간다
    # (소요 시간이 0.00x초로 찍히던 원인). 실제 끝난 시각은 clock_timestamp()
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE collection_run
            SET status = %s, total_count = %s, success_count = %s, error_message = %s, finished_at = clock_timestamp()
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



# ── 실패 재수집 (#84) ──────────────────────────────────

def resolve_failures(conn: psycopg.Connection, failure_ids: list[int]) -> None:
    if not failure_ids:
        return
    with conn.cursor() as cur:
        cur.execute("UPDATE collection_failure SET resolved_at = clock_timestamp() WHERE id = ANY(%s) AND resolved_at IS NULL",
                    (failure_ids,))


def bump_failures(conn: psycopg.Connection, failure_ids: list[int], *,
                  error_code: str | None, error_message: str | None) -> None:
    """재수집이 또 실패: 새 행을 만들지 않고 원래 행의 횟수와 마지막 오류를 갱신한다."""
    if not failure_ids:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE collection_failure
            SET retry_count = retry_count + 1, error_code = %s, error_message = %s
            WHERE id = ANY(%s) AND resolved_at IS NULL
            """,
            (error_code, error_message, failure_ids),
        )


def unresolved_failures(
    conn: psycopg.Connection,
    *,
    max_retry_count: int,
    exclude_error_codes: list[str],
    exclude_job_names: list[str],
    job_names: list[str] | None = None,
    limit: int = 10_000,
) -> list[dict[str, Any]]:
    """다시 수집할 미해결 실패와 원래 작업 조건 (collection_run)을 한 번에 읽는다."""
    query = """
        SELECT f.id, f.target_key, f.tr_id, f.retry_count, r.job_name, r.target_date, r.params
        FROM collection_failure f
        JOIN collection_run r ON r.id = f.run_id
        WHERE f.resolved_at IS NULL
          AND f.retry_count < %(max_retry)s
          AND coalesce(f.error_code, '') <> ALL(%(exclude_codes)s)
          AND r.job_name <> ALL(%(exclude_jobs)s)
    """
    args: dict[str, Any] = {"max_retry": max_retry_count, "exclude_codes": exclude_error_codes,
                            "exclude_jobs": exclude_job_names, "limit": limit}
    if job_names:
        query += " AND r.job_name = ANY(%(job_names)s)"
        args["job_names"] = job_names
    query += " ORDER BY f.id LIMIT %(limit)s"
    with conn.cursor() as cur:
        cur.execute(query, args)
        columns = [c.name for c in cur.description]
        return [dict(zip(columns, row)) for row in cur.fetchall()]
