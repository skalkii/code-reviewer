FROM python:3.11-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# System deps for cryptography (PyJWT[crypto]) wheel — slim image lacks them
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential libffi-dev libssl-dev curl \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.4 /uv /usr/local/bin/uv

COPY pyproject.toml uv.lock* ./
RUN uv pip install --system --no-deps -r <(uv pip compile pyproject.toml --quiet) || \
    uv pip install --system .

COPY app ./app
COPY tools ./tools

ENV PORT=3000
EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT}/health || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
