# syntax=docker/dockerfile:1.7
# Catalog GraphQL simulator image. Build context: repository root (needs the workspace lockfile).

FROM python:3.13-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY integrations/legacy-erp/pyproject.toml integrations/legacy-erp/pyproject.toml
COPY integrations/carrier-api/pyproject.toml integrations/carrier-api/pyproject.toml
COPY integrations/catalog-graphql/pyproject.toml integrations/catalog-graphql/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package promoops-catalog-sim --no-install-workspace
COPY integrations/catalog-graphql/src integrations/catalog-graphql/src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --package promoops-catalog-sim

FROM python:3.13-slim-trixie AS runtime
# Security updates newer than the base image, and no package manager at runtime: pip (and the copies of
# urllib3, msgpack and setuptools it vendors) is never used by the service (spec 6c, image scan).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip
RUN groupadd --system --gid 10004 catalog \
 && useradd --system --uid 10004 --gid catalog --no-create-home --shell /usr/sbin/nologin catalog
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/integrations/catalog-graphql/src /app/integrations/catalog-graphql/src
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    CATALOG_SIM_BIND_HOST=0.0.0.0 CATALOG_SIM_PORT=8203
USER 10004:10004
EXPOSE 8203
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8203/health', timeout=2)"
CMD ["python", "-m", "catalog_sim"]
