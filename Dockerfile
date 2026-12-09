# syntax=docker/dockerfile:1

# Default to a Debian 13 (trixie) slim image to match the target VMs. Override
# PYTHON_BASE_IMAGE in CI to pin a specific digest.
ARG PYTHON_BASE_IMAGE=python:3.14-slim-trixie
FROM ${PYTHON_BASE_IMAGE}

# uv for fast, reproducible installs straight from uv.lock.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:${PATH}"

WORKDIR /app

# 1) Install runtime dependencies first, from the lockfile only, so this layer
#    stays cached until pyproject.toml / uv.lock change.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# 2) Application source.
COPY . .

# 3) Run as an unprivileged user.
RUN useradd --create-home --uid 1000 app-user \
    && chown -R app-user:app-user /app
USER app-user

# uvicorn binds 0.0.0.0:8000 (see app.config.mcp_server_port).
EXPOSE 8000

CMD ["python", "-m", "app.main"]
