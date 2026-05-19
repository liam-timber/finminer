"""SQLite DB 내용을 터미널에 간단히 출력합니다."""

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "finminer.db"

if not DB.exists():
    print(f"DB 없음: {DB}")
    sys.exit(1)

conn = sqlite3.connect(DB)
tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
print(f"DB: {DB}")
print(f"tables: {tables}")
print(f"stocks: {conn.execute('SELECT COUNT(*) FROM stocks').fetchone()[0]}")
print(f"collect_runs: {conn.execute('SELECT COUNT(*) FROM collect_runs').fetchone()[0]}")
print("\n[stocks sample]")
for row in conn.execute(
    "SELECT market, shcode, hname FROM stocks ORDER BY shcode LIMIT 5"
):
    print(row)
print("\n[latest collect_runs]")
for row in conn.execute(
    "SELECT id, market, row_count, success, created_at FROM collect_runs ORDER BY id DESC LIMIT 3"
):
    print(row)
conn.close()
