import os
from pathlib import Path

DEFAULT_DB_PATH = Path("data") / "finminer.db"


def database_url() -> str:
    return os.getenv("DATABASE_URL", f"sqlite:///{DEFAULT_DB_PATH.as_posix()}")
