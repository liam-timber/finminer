"""finminer DB·Redis 접속 (#203). 접속 정보는 compose가 넘기는 FINMINER_* 환경 변수에서만 읽는다 (코드에 값 없음).

Airflow 이미지에 redis(6.x)·psycopg(3.x)가 들어 있어 따로 설치하지 않는다 (3.4.1 실측).
"""

from __future__ import annotations

import os

import psycopg
import redis


def pg() -> psycopg.Connection:
    return psycopg.connect(host=os.environ["FINMINER_PG_HOST"], port=int(os.environ.get("FINMINER_PG_PORT", "5432")),
                           dbname=os.environ["FINMINER_PG_DB"], user=os.environ["FINMINER_PG_USER"],
                           password=os.environ["FINMINER_PG_PASSWORD"], connect_timeout=10)


def redis_client() -> redis.Redis:
    return redis.Redis(host=os.environ["FINMINER_REDIS_HOST"], port=int(os.environ.get("FINMINER_REDIS_PORT", "6379")),
                       password=os.environ.get("FINMINER_REDIS_PASSWORD") or None, decode_responses=True,
                       socket_timeout=10)
