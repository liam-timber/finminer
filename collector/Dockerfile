# finminer 수집기 이미지 (#41)
# - 베이스·uv 버전은 고정. 올릴 때는 로컬 테스트를 통과한 버전으로
# - non-root(uid 10001)로 실행. 코드·가상환경은 root 소유라 실행 사용자가 고칠 수 없다
# - 비밀 값은 이미지에 넣지 않는다. 실행할 때 compose가 .env를 환경 변수로 넘긴다
FROM ghcr.io/astral-sh/uv:0.13.0 AS uv

FROM python:3.14.10-slim-trixie

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Seoul \
    PATH=/app/.venv/bin:$PATH

WORKDIR /app

# 의존성 먼저 (코드만 바뀌면 이 층은 캐시를 쓴다). 테스트 도구(dev)는 넣지 않는다
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY finminer_collector ./finminer_collector

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin collector
USER 10001

ENTRYPOINT ["python", "-m", "finminer_collector"]
CMD ["worker"]
