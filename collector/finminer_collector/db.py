"""PostgreSQL 연결과 멱등 upsert.

- 테이블을 만들거나 바꾸지 않는다. 스키마는 Flyway(api/)가 기준.
- 저장은 전부 INSERT ... ON CONFLICT (유니크 키) DO UPDATE. 재수집해도 중복이 생기지 않는다.
- 여러 행은 묶어서(batch) 보낸다. 행마다 SQL을 따로 보내지 않는다 (N+1 방지).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

DEFAULT_BATCH_SIZE = 1000


def create_pool(conninfo: str, *, min_size: int = 1, max_size: int = 4) -> ConnectionPool:
    # 세션 시간대를 고정해 DATE·TIMESTAMPTZ 해석이 서버 설정에 흔들리지 않게 한다
    return ConnectionPool(
        conninfo,
        min_size=min_size,
        max_size=max_size,
        kwargs={"options": "-c timezone=Asia/Seoul"},
        open=True,
    )


def upsert(
    conn: psycopg.Connection,
    table: str,
    rows: Sequence[Mapping[str, Any]],
    conflict_columns: Sequence[str],
    *,
    update_columns: Sequence[str] | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> int:
    """rows를 table에 멱등 upsert하고 처리한 행 수를 돌려준다.

    - conflict_columns: 유니크 키(또는 PK) 컬럼. 같은 키가 있으면 UPDATE.
    - update_columns: 갱신할 컬럼. 기본은 conflict_columns를 뺀 전부.
    - 모든 행은 같은 컬럼 집합이어야 한다.
    - 식별자는 sql.Identifier로 감싸 SQL 주입을 막는다.
    """
    if not rows:
        return 0
    columns = list(rows[0].keys())
    for row in rows:
        if list(row.keys()) != columns:
            raise ValueError("upsert: 모든 행의 컬럼 순서와 구성이 같아야 합니다")
    missing = [c for c in conflict_columns if c not in columns]
    if missing:
        raise ValueError(f"upsert: conflict 컬럼이 행에 없습니다: {missing}")
    if update_columns is None:
        update_columns = [c for c in columns if c not in conflict_columns]

    if update_columns:
        on_conflict = sql.SQL("DO UPDATE SET {}").format(
            sql.SQL(", ").join(
                sql.SQL("{c} = EXCLUDED.{c}").format(c=sql.Identifier(c)) for c in update_columns
            )
        )
    else:
        on_conflict = sql.SQL("DO NOTHING")

    statement = sql.SQL("INSERT INTO {table} ({cols}) VALUES ({vals}) ON CONFLICT ({keys}) {action}").format(
        table=sql.Identifier(table),
        cols=sql.SQL(", ").join(map(sql.Identifier, columns)),
        vals=sql.SQL(", ").join(sql.Placeholder() * len(columns)),
        keys=sql.SQL(", ").join(map(sql.Identifier, conflict_columns)),
        action=on_conflict,
    )

    count = 0
    with conn.cursor() as cur:
        for start in range(0, len(rows), batch_size):
            chunk = rows[start : start + batch_size]
            cur.executemany(statement, [tuple(r[c] for c in columns) for r in chunk])
            count += len(chunk)
    return count


def stock_id_map(conn: psycopg.Connection, as_of: date | None = None) -> dict[str, int]:
    """종목코드 → stock_id를 한 번에 읽는다. 행마다 SELECT하지 않는다.

    종목코드는 상장폐지 후 다른 종목에 재사용될 수 있다 (uk_stock_code_listed).
    - as_of=None: 현재 상장 중인 종목만
    - as_of=날짜: 그날 상장되어 있던 종목 (백필용. 생존자 편향 방지를 위해 지금은 폐지된 종목도 포함)
      상장일이 아직 비어 있는(NULL) 종목은 상장 시작을 모르므로 폐지일 조건만 본다.
    """
    with conn.cursor() as cur:
        if as_of is None:
            cur.execute("SELECT stock_code, id FROM stock WHERE delisted_date IS NULL")
        else:
            cur.execute(
                """
                SELECT stock_code, id FROM stock
                WHERE (listed_date IS NULL OR listed_date <= %(d)s)
                  AND (delisted_date IS NULL OR delisted_date > %(d)s)
                """,
                {"d": as_of},
            )
        result: dict[str, int] = {}
        for code, stock_id in cur.fetchall():
            if code in result:
                raise RuntimeError(f"같은 날 같은 종목코드가 두 종목에 매핑됨: {code} (as_of={as_of})")
            result[code] = stock_id
        return result


@dataclass(frozen=True)
class StockPeriod:
    id: int
    listed_date: date | None
    delisted_date: date | None

    def active_on(self, d: date) -> bool:
        """그날 상장되어 있었는지. 상장일이 비어 있으면(NULL) 폐지일 조건만 본다 (stock_id_map과 같은 기준)."""
        return (self.listed_date is None or self.listed_date <= d) and (
            self.delisted_date is None or self.delisted_date > d)


def stock_periods(conn: psycopg.Connection, stock_code: str) -> list[StockPeriod]:
    """한 종목코드를 쓴 종목들의 상장 기간. 백필에서 날짜마다 올바른 stock_id를 고를 때 쓴다."""
    with conn.cursor() as cur:
        cur.execute("SELECT id, listed_date, delisted_date FROM stock WHERE stock_code = %s ORDER BY id",
                    (stock_code,))
        return [StockPeriod(*row) for row in cur.fetchall()]


def chunked(items: Iterable[Any], size: int) -> Iterable[list[Any]]:
    batch: list[Any] = []
    for item in items:
        batch.append(item)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch
