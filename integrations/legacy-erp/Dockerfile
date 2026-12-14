# syntax=docker/dockerfile:1.7
# Legacy ERP simulator image. Build context: repository root (needs uv.lock, the WSDL contract and the legacy DDL).

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY integrations/legacy-erp/pyproject.toml integrations/legacy-erp/pyproject.toml
COPY integrations/carrier-api/pyproject.toml integrations/carrier-api/pyproject.toml
COPY integrations/catalog-graphql/pyproject.toml integrations/catalog-graphql/pyproject.toml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package promoops-legacy-erp-sim --no-install-workspace
COPY integrations/legacy-erp/src integrations/legacy-erp/src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --package promoops-legacy-erp-sim

FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
# Security updates newer than the base image, and no package manager at runtime: pip (and the copies of
# urllib3, msgpack and setuptools it vendors) is never used by the service (spec 6c, image scan).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip
RUN groupadd --system --gid 10002 erp \
 && useradd --system --uid 10002 --gid erp --no-create-home --shell /usr/sbin/nologin erp
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/integrations/legacy-erp/src /app/integrations/legacy-erp/src
COPY contracts/legacy-erp /app/contracts/legacy-erp
COPY database/legacy-schema /app/database/legacy-schema
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    ERP_SIM_BIND_HOST=0.0.0.0 ERP_SIM_PORT=8201 \
    ERP_SIM_WSDL_FILE=/app/contracts/legacy-erp/LegacyErpOrderService.wsdl \
    ERP_SIM_SCHEMA_FILE=/app/database/legacy-schema/001_legacy_erp.sql
USER 10002:10002
EXPOSE 8201
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8201/health', timeout=2)"
CMD ["python", "-m", "legacy_erp_sim"]
