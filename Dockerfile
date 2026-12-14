# syntax=docker/dockerfile:1.7
# One image for all PromoOps Python services; the command selects the process (ADR-0001).

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first (cached layer), then the project itself. --frozen: uv.lock is the source of truth.
COPY pyproject.toml uv.lock ./
# Workspace member manifest: needed to resolve the lockfile, the simulator itself is not installed here.
COPY integrations/legacy-erp/pyproject.toml integrations/legacy-erp/pyproject.toml
COPY integrations/carrier-api/pyproject.toml integrations/carrier-api/pyproject.toml
COPY integrations/catalog-graphql/pyproject.toml integrations/catalog-graphql/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY README.md alembic.ini ./
COPY src ./src
COPY database ./database
COPY contracts ./contracts
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
# Security updates newer than the base image, and no package manager at runtime: pip (and the copies of
# urllib3, msgpack and setuptools it vendors) is never used by the service (spec 6c, image scan).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip
RUN groupadd --system --gid 10001 promoops \
 && useradd --system --uid 10001 --gid promoops --no-create-home --shell /usr/sbin/nologin promoops
WORKDIR /app
COPY --from=build --chown=root:root /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PROMOOPS_BIND_HOST=0.0.0.0
USER 10001:10001
# Default: inventory MCP server. Compose/Kubernetes override the command per service.
EXPOSE 8101
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PROMOOPS_PORT\",\"8101\")}/health/live', timeout=2)"
CMD ["python", "-m", "promoops.mcp_servers.inventory"]
