# Pactline application image (used by the `full` Compose profile and CI smoke test).
FROM python:3.12-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first, for layer caching.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY contracts ./contracts
COPY transform ./transform
COPY app ./app
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 pactline && chown -R pactline /app
USER pactline

ENV PATH="/app/.venv/bin:$PATH"
CMD ["pactline", "--help"]
