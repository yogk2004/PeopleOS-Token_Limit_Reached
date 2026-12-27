# API and worker image (Compose profile `app`). docker-compose.yml publishes its ports on
# 127.0.0.1 only. Dependencies come from the hashed lockfile, so the image holds the same
# versions as a developer machine.
FROM python:3.12-slim

# uv, pinned to the version the lockfile was made with
COPY --from=ghcr.io/astral-sh/uv:0.11.29 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# dependencies first, so a code change does not reinstall them
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# the application: kernel, packs, policies, company data, config, migrations and docs
COPY peopleos ./peopleos
COPY packs ./packs
COPY policies ./policies
COPY companies ./companies
COPY config ./config
COPY governance ./governance
COPY migrations ./migrations
COPY scripts ./scripts
COPY docs ./docs
COPY LICENSE LICENSES.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

EXPOSE 8000
# docker-compose.yml overrides this for the worker (`peopleos run worker`)
CMD ["peopleos", "run", "api", "--host", "0.0.0.0", "--port", "8000"]
