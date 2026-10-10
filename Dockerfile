# harvester service image: REST API + MCP (streamable HTTP) on port 8000.
#
# The Playwright base image ships Chromium and its system deps; its tag must
# match the `playwright` version in poetry.lock (currently 1.62.0).
#
#   docker compose up -d --build        (see docker-compose.yml)

FROM mcr.microsoft.com/playwright/python:v1.62.0-noble

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=true \
    PATH="/app/.venv/bin:${PATH}"

# Poetry in its own venv (the system Python is PEP 668 externally managed;
# the base image ships without the venv module).
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-venv \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/poetry \
 && /opt/poetry/bin/pip install "poetry==1.8.3"

WORKDIR /app

# Dependencies first, so source edits don't bust this layer.
COPY pyproject.toml poetry.lock poetry.toml README.md ./
RUN /opt/poetry/bin/poetry install --only main --no-root

COPY src ./src
RUN /opt/poetry/bin/poetry install --only main

# Hand-written site profiles (sessions under profiles/auth are never baked in).
COPY profiles ./profiles

ENV HARVEST_HOST=0.0.0.0 \
    HARVEST_PORT=8000 \
    HARVEST_RUNS_DIR=/app/runs \
    HARVEST_PROFILES_DIR=/app/profiles

RUN mkdir -p /app/runs /app/profiles/auth && chown -R pwuser:pwuser /app/runs /app/profiles
USER pwuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"

CMD ["harvest", "serve"]
