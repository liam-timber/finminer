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

    # 접속 정보는 전부 기본값 없이 .env에서만 읽는다. 하나라도 없으면 시작할 때 바로 오류
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    postgres_password: SecretStr
    redis_host: str
    redis_port: int
    redis_password: SecretStr

    # LS증권 Open API. LS 작업을 돌릴 때만 필요해서 워커 시작은 막지 않고, LS 어댑터를 만들 때 검사한다
    ls_app_key: SecretStr | None = None
    ls_app_secret: SecretStr | None = None
    ls_base_url: str | None = None

    # Open DART (공시·재무·배당·회사 매핑, #125). DART 작업을 돌릴 때만 필요. 주소는 공개 값이라 코드에 둔다
    dart_api_key: SecretStr | None = None
    # DART 하루 호출 예산 (#135). 개인 키 한도는 하루 2만 건(83종 API 합산, DART 공지)이라 그보다 낮게 두고,
    # 넘으면 작업을 다음 날 아침으로 미룬다 (#141)
    dart_daily_budget: int = 19_000
    # 백필 큐 작업이 쓸 수 있는 DART 하루 사용량 (#179). 나머지(약 3,000)는 매일 공시·재무 수집용
    dart_backfill_budget: int = 16_000

    # 공공데이터포털 (배당 #18 등). 그 작업을 돌릴 때만 필요. 일반 인증키(Decoding) 값을 그대로 넣는다
    data_go_kr_service_key: SecretStr | None = None

    # 로그: text(로컬) 또는 json(서버 컨테이너, compose에서 지정). 접속 정보가 아니라 기본값을 둔다
    log_format: str = "text"
    log_level: str = "INFO"
    # 작업 종류별·날짜별 로그 파일 폴더 (#92). 서버 컨테이너는 compose가 /logs로 지정. 비우면 파일로 쓰지 않음
    log_dir: str | None = None

    # 작업 큐
    job_stream: str = "job:collect"            # 우선: 매일·예약·재수집 (#123)
    job_backfill_stream: str = "job:backfill"  # 종목별 백필. 우선 큐가 비었을 때만 처리
    job_group: str = "collectors"
    # 스트림 보관 한도 (처리한 작업도 이만큼 남는다). 전 종목 × 여러 작업 백필(약 5,500개)이 들어가게
    job_stream_maxlen: int = 50_000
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
        secrets = [self.postgres_password, self.redis_password, self.ls_app_key, self.ls_app_secret, self.dart_api_key,
                   self.data_go_kr_service_key]
        return [s.get_secret_value() for s in secrets if s is not None and s.get_secret_value()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
