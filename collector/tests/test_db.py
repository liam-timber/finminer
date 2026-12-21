from datetime import date

import pytest

from finminer_collector.db import stock_id_map, upsert


def test_upsert_is_idempotent_and_updates(pool):
    rows = [
        {"trade_date": date(2026, 12, 24), "is_open": True, "note": None},
        {"trade_date": date(2026, 12, 25), "is_open": False, "note": "성탄절"},
    ]
    with pool.connection() as conn:
        assert upsert(conn, "trading_calendar", rows, ["trade_date"]) == 2
        # 같은 키로 다시 넣으면 중복 없이 갱신
        rows[0]["note"] = "수정됨"
        upsert(conn, "trading_calendar", rows, ["trade_date"])
        result = conn.execute("SELECT trade_date, note FROM trading_calendar ORDER BY trade_date").fetchall()
    assert result == [(date(2026, 12, 24), "수정됨"), (date(2026, 12, 25), "성탄절")]


def test_upsert_batches_large_input(pool):
    rows = [{"trade_date": date(2020, 1, 1).fromordinal(date(2020, 1, 1).toordinal() + i), "is_open": True, "note": None}
            for i in range(2500)]
    with pool.connection() as conn:
        assert upsert(conn, "trading_calendar", rows, ["trade_date"], batch_size=1000) == 2500
        assert conn.execute("SELECT count(*) FROM trading_calendar").fetchone()[0] == 2500


def test_upsert_rejects_mismatched_rows(pool):
    with pool.connection() as conn, pytest.raises(ValueError):
        upsert(conn, "trading_calendar", [{"trade_date": date(2026, 1, 2), "is_open": True},
                                          {"is_open": True, "trade_date": date(2026, 1, 3)}], ["trade_date"])


def test_stock_id_map_respects_code_reuse(pool):
    """폐지된 종목코드가 다른 종목에 재사용돼도 날짜 기준으로 올바른 종목을 찾는다 (생존자 편향 방지)."""
    with pool.connection() as conn:
        company_id = conn.execute(
            "INSERT INTO company (corp_code, name) VALUES ('00000001', '테스트') RETURNING id").fetchone()[0]
        old_id = conn.execute(
            """INSERT INTO stock (company_id, stock_code, isin, name, market, stock_type, listed_date, delisted_date)
               VALUES (%s, '123456', 'KR0000000001', '옛종목', 'KOSDAQ', 'COMMON', '2010-01-04', '2015-06-30')
               RETURNING id""", (company_id,)).fetchone()[0]
        new_id = conn.execute(
            """INSERT INTO stock (company_id, stock_code, isin, name, market, stock_type, listed_date)
               VALUES (%s, '123456', 'KR0000000002', '새종목', 'KOSPI', 'COMMON', '2020-03-02')
               RETURNING id""", (company_id,)).fetchone()[0]

        assert stock_id_map(conn)["123456"] == new_id
        assert stock_id_map(conn, as_of=date(2012, 5, 1))["123456"] == old_id
        assert "123456" not in stock_id_map(conn, as_of=date(2017, 1, 2))
        conn.execute("TRUNCATE stock, company RESTART IDENTITY CASCADE")
