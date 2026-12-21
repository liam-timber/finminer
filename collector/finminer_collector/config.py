"""설정. 저장소 루트의 .env를 읽는다 (api/와 같은 파일, git 제외)."""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "finminer"
    postgres_user: str = "finminer"
    postgres_password: SecretStr = SecretStr("")

    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_password: SecretStr = SecretStr("")

    # 작업 큐
    job_stream: str = "job:collect"
    job_group: str = "collectors"
    job_stream_maxlen: int = 10_000
    job_max_attempts: int = 3
    # 이 시간(ms) 동안 ACK 없이 멈춘 작업은 다른 워커가 회수한다
    job_claim_idle_ms: int = 5 * 60 * 1000

    def postgres_conninfo(self) -> str:
        return (
            f"host={self.postgres_host} port={self.postgres_port} "
            f"dbname={self.postgres_db} user={self.postgres_user} "
            f"password={self.postgres_password.get_secret_value()}"
        )

    def secret_values(self) -> list[str]:
        """로그 마스킹 대상."""
        values = [self.postgres_password.get_secret_value(), self.redis_password.get_secret_value()]
        return [v for v in values if v]


@lru_cache
def get_settings() -> Settings:
    return Settings()
