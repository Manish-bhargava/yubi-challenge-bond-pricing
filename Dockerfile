# syntax=docker/dockerfile:1
# BondForge: minimal, reproducible runtime image. By default it evaluates the bundled
# synthetic sample (data/sample/evaluation.json); `health`, `validate` and `evaluate` are
# available as commands.
# Base images are pinned by tag AND digest so a rebuild cannot silently pick up a different image.

FROM ghcr.io/astral-sh/uv:0.10.0@sha256:78a7ff97cd27b7124a5f3c2aefe146170793c56a1e03321dd31a289f6d82a04f AS uv

FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    UV_FROZEN=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app

# Dependency layer first so that source edits do not invalidate it.
# --frozen: install exactly what uv.lock says; fail rather than re-resolve.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev

COPY src/ ./src/
COPY data/sample/ ./data/sample/

ENV PYTHONPATH=/app/src \
    PATH=/opt/venv/bin:$PATH

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin bondforge
USER bondforge

ENTRYPOINT ["python", "-m", "cli.main"]
CMD ["evaluate", "data/sample/evaluation.json"]
