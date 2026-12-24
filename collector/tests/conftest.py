"""테스트 환경: 실제 PostgreSQL 17 + Redis 8.12 컨테이너에 api/의 Flyway V1을 그대로 적용한다.

실제 .env는 읽지 않는다 (_env_file=None). 운영 DB에는 접근하지 않는다.
"""

from pathlib import Path

import psycopg
import pytest
import redis
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from finminer_collector.config import REPO_ROOT, Settings
from finminer_collector.db import create_pool

MIGRATIONS = REPO_ROOT / "api" / "src" / "main" / "resources" / "db" / "migration"


@pytest.fixture(scope="session")
def pg_container():
    with PostgresContainer("postgres:17", username="test", password="test", dbname="test", driver=None) as pg:
        conninfo = (
            f"host={pg.get_container_host_ip()} port={pg.get_exposed_port(5432)} "
            "dbname=test user=test password=test"
        )
        with psycopg.connect(conninfo, autocommit=True) as conn:
            for path in sorted(MIGRATIONS.glob("V*__*.sql"), key=lambda p: int(p.name[1:].split("__")[0])):
                conn.execute(Path(path).read_text(encoding="utf-8"))
        yield pg


@pytest.fixture(scope="session")
def redis_container():
    with RedisContainer("redis:8.12") as r:
        yield r


@pytest.fixture()
def settings(pg_container, redis_container) -> Settings:
    return Settings(
        _env_file=None,
        postgres_host=pg_container.get_container_host_ip(),
        postgres_port=int(pg_container.get_exposed_port(5432)),
        postgres_db="test",
        postgres_user="test",
        postgres_password="test",
        redis_host=redis_container.get_container_host_ip(),
        redis_port=int(redis_container.get_exposed_port(6379)),
        redis_password="",
        job_stream="job:test",
        job_backfill_stream="job:test:backfill",
        job_max_attempts=2,
        job_claim_idle_ms=100,
    )


@pytest.fixture()
def pool(settings):
    p = create_pool(settings.postgres_conninfo())
    yield p
    with p.connection() as conn:
        conn.execute("TRUNCATE trading_calendar, collection_failure, collection_run RESTART IDENTITY CASCADE")
    p.close()


@pytest.fixture()
def redis_client(settings):
    client = redis.Redis(host=settings.redis_host, port=settings.redis_port, decode_responses=True)
    yield client
    client.flushdb()
    client.close()
