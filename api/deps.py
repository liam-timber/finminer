from collections.abc import Generator

from sqlalchemy.orm import Session

from db.session import SessionLocal, init_db


def get_db() -> Generator[Session, None, None]:
    init_db()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
