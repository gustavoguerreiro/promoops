# PromoOps — Secure AI Integration Platform for the Promotional Products Industry

PromoOps gives AI agents **safe, narrow, authenticated access to business systems** through Model Context Protocol (MCP) servers. It targets a fictional promotional-products supplier: inventory across warehouses, decoration and production, quotes, purchase orders, shipping.

> **Independent portfolio project.** PromoOps is inspired by public information about the promotional products industry. It is **not affiliated with or endorsed by HIT Promotional Products** or PromoStandards, and it does not reproduce any company's internal systems. All data is synthetic, and every external system is a local simulation.

**Current state: Phases 1–5 complete.**
- Four MCP servers over SQL, a SOAP legacy ERP, a REST carrier, a GraphQL catalog and S3-compatible storage.
- An agent that answers the primary scenario through them, with a code-computed, persisted quote: `make agent` (scripted provider by default, or Claude with `PROMOOPS_AGENT_LLM_MODE=anthropic`).
- Background monitoring jobs (Celery + Redis) that raise operational alerts, and an operations dashboard (React) for asking the agent, checking stock and orders, approving purchase orders, auditing and watching integrations and LLM usage: http://localhost:5180.
- Observability: Prometheus metrics, OpenTelemetry traces across the API, agent and MCP servers, a Grafana dashboard and runbooks: `make obs-up`, [runbooks](docs/runbooks/).
- Later phases are specified but not built yet. See [Project status](docs/PROJECT_STATUS.md) and [Known limitations](docs/engineering-log/KNOWN_LIMITATIONS.md).

## The problem

Operations staff answer questions like *"Can we ship 2,000 custom blue bottles to Miami in 10 business days?"* by hand, across an ERP, a carrier and a catalog system. An AI assistant can help, but only if:
- it cannot run arbitrary queries;
- it cannot grant itself permissions;
- it cannot act on instructions hidden in data;
- its numbers come from deterministic code, not from the model.

PromoOps is built around that constraint. The LLM chooses tools and explains results; Python domain code owns business rules, money, authorization and state.

## What works today (Phase 1)

```mermaid
flowchart LR
    C[MCP client<br/>SDK Client, Streamable HTTP] -- Bearer JWT --> M[inventory-mcp<br/>MCPServer, mcp 2.3.0]
    C -- client_credentials --> K[Keycloak<br/>realm-as-code]
    M -. JWKS .-> K
    M --> S[InventoryService<br/>pure allocation rules]
    A[FastAPI /api/v1] --> S
    S --> P[(PostgreSQL 17)]
    M --> T[(tool_invocations audit)]
```

- **MCP server** `inventory-mcp` implementing protocol revision **2026-07-28** over Streamable HTTP. It exposes one deliberately designed tool, `check_stock_availability`:
  - strict input schema (SKU pattern, bounded quantity, bounded unique warehouse filter);
  - typed output schema with an allocation plan, per-warehouse stock, and data freshness (`data_as_of`, `stale_data`);
  - stable error codes.
- **OAuth 2.1 resource server:**
  - RFC 9728 protected-resource metadata, 401 with `resource_metadata`, and 403 `insufficient_scope`.
  - RS256-only JWT validation against a pinned JWKS, with exact issuer and audience.
  - Two independent audience checks (PyJWT and the SDK), and a per-tool scope check as defence in depth.
  - Host/Origin DNS-rebinding protection.
- **Deterministic domain rules:**
  - available-to-promise;
  - safety stock that normal orders never consume;
  - single-warehouse preference, then split shipment;
  - explicit `REQUIRES_SPLIT_SHIPMENT` and `REQUIRES_SAFETY_STOCK` outcomes that need a human decision.
- **REST API** (FastAPI) reusing the same service, with RFC 9457 problem responses and correlation IDs.
- **Durable audit** of every tool call that reaches the tool body: subject, client, outcome, error code, latency and sanitized arguments. Requests refused earlier (no token, missing scope, schema violations) appear only in the access log ([known limitation](docs/engineering-log/KNOWN_LIMITATIONS.md)).
- **Untrusted data handling:** a seeded product description contains a prompt-injection payload. It is returned strictly as data, and no tool exists that could act on it.

## Quick start

Prerequisites: Docker (with Compose v2), [uv](https://docs.astral.sh/uv/), GNU make, and Node.js 22+ for the dashboard. No API keys, cloud accounts or paid services are needed.

```bash
make bootstrap   # uv sync --frozen; create .env with freshly generated local-only secrets
make up          # build image; start postgres, keycloak, migrations, inventory-mcp, api (waits for health)
make seed        # deterministic synthetic data (idempotent)
make demo        # real MCP client + real Keycloak token against the running server
make test        # unit + integration + MCP contract tests (Testcontainers PostgreSQL)
make test-e2e    # E2E against the running stack with real Keycloak tokens
make jobs        # run every background job now (they also run every minute)
make web         # operations dashboard on http://localhost:5180 (sign in as a demo user)
make test-web    # Playwright E2E of the dashboard through the real Keycloak login
make obs-up      # Prometheus :9090, Jaeger :16686, Grafana :3000 (admin / GRAFANA_ADMIN_PASSWORD), tracing on
make k8s-up      # the whole platform on a local Kind cluster (needs kind, helm, kubectl; stop Compose first)
make k8s-smoke   # smoke tests against the cluster; make k8s-gitops hands it to Argo CD
make scan        # gitleaks, pip-audit, npm audit, Trivy (config and images); make ci-lint, make tf-validate
make down        # stop (make clean also deletes volumes)
```

**Dashboard.** After `make up && make seed`, open http://localhost:5180 (the dashboard runs as a container; `make web-dev` starts the Vite dev server instead). Sign in with one of the synthetic users; their shared password is `DEMO_USERS_PASSWORD` in your generated `.env`. Each role sees different pages, and the API enforces the same limits:

| User | Role | Pages |
|---|---|---|
| `olivia.ops`, `otto.ops` | operations manager | all; approve each other's purchase orders |
| `rita.rep` | sales rep (drafts purchase orders for assigned customers) | overview, assistant, inventory, orders, integrations |
| `sam.support` | support agent | overview, assistant, inventory, orders, integrations |
| `will.warehouse` | warehouse operator | overview, assistant, inventory, integrations |
| `andy.auditor` | auditor | overview, audit, integrations, LLM usage |

The demo prints, in order:
1. The negotiated protocol version and the discovered tool schema.
2. Seven inventory scenarios: single warehouse, split shipment, split disallowed, safety stock, insufficient, stale data, injection payload.
3. Rejected inputs: unknown SKU, discontinued SKU, SQL-shaped argument.
4. An HTTP 401 without a token and an HTTP 403 for a token that lacks `inventory:read`.

| Service | URL (127.0.0.1 only) |
|---|---|
| inventory-mcp | http://localhost:8101/mcp (metadata: `/.well-known/oauth-protected-resource/mcp`) |
| API | http://localhost:8000/docs |
| Keycloak | http://localhost:8180 (admin password in `.env`) |

To explore the server interactively, see [MCP compatibility policy → Inspecting the server](docs/mcp/compatibility-policy.md#inspecting-the-server).

## MCP tools

| Server | Tool | Scope | Status |
|---|---|---|---|
| inventory-mcp | `check_stock_availability` | `inventory:read` | Implemented, tested |
| orders-mcp | `get_order_status`, `get_purchase_order`, `list_delayed_orders` (simulated legacy ERP over SOAP) | `orders:read` | Implemented, tested |
| logistics-mcp | `calculate_shipping_cost`, `estimate_delivery_date`, `track_shipment`, `list_shipment_exceptions` (simulated carrier REST API) | `logistics:read` | Implemented, tested |
| catalog-mcp | `search_products`, `get_product_details`, `get_decoration_options`, `price_product` (simulated GraphQL catalog; fixed documents only), `list_product_assets`, `get_product_asset_link` (S3-compatible storage, verified 5-minute links) | `catalog:read` | Implemented, tested |

Generic tools (SQL, shell, HTTP, file paths) are prohibited by design. A contract test asserts the exact published tool set.

## Security model (summary)

Authorization is enforced in four layers at the server that owns the resource: token → audience → scope → ownership and state. Hiding tools from the model is never treated as a security control. Details:
- [Threat model](docs/security/threat-model.md): STRIDE plus AI-specific threats.
- [Authorization model](docs/security/authorization-model.md)
- [ADR-0004](docs/adr/0004-authentication-and-token-audiences.md)
- [Security test plan](docs/security/security-test-plan.md)

Planned for Phase 4: human approval bound to a payload digest, and idempotent execution with an explicit uncertain state ([ADR-0005](docs/adr/0005-human-approval-and-idempotent-execution.md)).

## Testing

| Suite | What is real |
|---|---|
| Unit (`tests/unit`) | Domain rules, JWT attacks (`alg:none`, HS256 key confusion, wrong `aud`/`iss`, expiry, `kid`-flood rate limiting, JWKS outage), schema rejection, log redaction, in-tool authorization |
| Integration (`tests/integration`) | PostgreSQL 17 via Testcontainers; Alembic migrations; model/migration parity; DB constraints; statement timeout; REST API |
| Contract (`tests/contract`) | Real uvicorn + real MCP SDK client over Streamable HTTP: discovery, schemas, valid and invalid calls, 401/403, Origin/Host, protocol version, legacy-protocol client, audit rows |
| E2E (`tests/e2e`) | Real Keycloak-issued tokens against the containerized server |

Latest recorded results are in [PROJECT_STATUS.md](docs/PROJECT_STATUS.md).

## Documentation map

- Specs: [PRD](specs/PRD.md) · [Architecture](specs/ARCHITECTURE.md) (with Mermaid diagrams) · [MCP contracts](specs/MCP_CONTRACTS.md) · [Data model](specs/DATA_MODEL.md) · [API](specs/API_CONTRACTS.md) · [Security](specs/SECURITY.md) · [Tests](specs/TEST_STRATEGY.md) · [Deployment](specs/DEPLOYMENT.md) · [Acceptance criteria](specs/ACCEPTANCE_CRITERIA.md)
- Decisions: [ADRs](docs/adr/)
- Research: [job description analysis](docs/research/job-description-analysis.md), [public industry research](docs/research/), [technical standards](docs/research/technical-standards.md)
- Process: [traceability matrix](docs/requirements-traceability-matrix.md) · [reviews](docs/reviews/) · [changelog](docs/engineering-log/CHANGELOG.md)

## Roadmap

| Phase | Content | Status |
|---|---|---|
| 0 | Research, specs, ADRs, threat model | Done |
| 1 | Secure MCP vertical slice | Done, independently reviewed by AI reviewers; human review pending |
| 2 | 2a SOAP legacy ERP + orders-mcp; 2b REST carrier + logistics-mcp; 2c GraphQL catalog + catalog-mcp; 2d S3-compatible assets | Done; each slice reviewed by an AI reviewer |
| 3 | Agent orchestration (Anthropic + deterministic scripted provider), budgets, cost tracking, deterministic quotes | Done; reviewed by an AI reviewer; live Claude run pending approval |
| 4 | Browser SSO, delegation, PO drafts → human approval → idempotent execution | Done: delegated agent runs (4a), PO drafts and human approval bound to a digest (4b), idempotent ERP execution and reconciliation (4c); each reviewed by an AI reviewer |
| 5 | Celery/Redis jobs, alerts, Redis cache, React dashboard with role-based pages, Playwright E2E | Done; reviewed by an AI reviewer; inspected in a real browser |
| 6 | Observability (6a); Helm, Kind, Argo CD (6b); GitHub Actions, Terraform for AWS, scanning (6c) | Done locally: Kind deployment tested, workflows and Terraform validated (never run on GitHub or applied to AWS); each slice reviewed by an AI reviewer |
| 7 | Hardening, performance, demo and interview prep | Planned |
