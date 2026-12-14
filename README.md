# PromoOps — Secure AI Integration Platform for the Promotional Products Industry

PromoOps gives AI agents **narrow, authenticated and audited access to business systems** through Model Context Protocol (MCP) servers. It models a fictional promotional-products supplier: inventory across warehouses, decoration, pricing, quotes, purchase orders and shipping.

> **Independent portfolio project.**
> - PromoOps is an independent portfolio project, inspired by publicly available information about the promotional products industry.
> - It is **not affiliated with or endorsed by HIT Promotional Products** or PromoStandards.
> - It does not claim to reproduce any company's internal systems.
> - All data is synthetic, and every enterprise system (ERP, carrier, catalog, storage) is a local simulator.

## Why I built this

I built PromoOps because I want to work on the AI team at HIT Promotional Products. The AI Software Engineer posting describes work I find compelling:
- MCP servers that give the team's AI agents safe access to business systems;
- connections to SQL, a legacy ERP, REST, SOAP, GraphQL and cloud storage;
- containers, Kubernetes and CI/CD;
- a spec before the code, and review of every change.

Rather than describe that work in a cover letter, I tried to do a small version of it, in the stack the posting names:
- the industry's own problems: stock across warehouses, decoration lead times, freight and order status;
- a simulated SOAP ERP shaped after the public PromoStandards services.

Everything here is built on public information and synthetic data. I would like to talk about what I got right and what I would do differently with access to the real systems.

![Operations overview: alerts raised by background jobs, integration health and job status](docs/screenshots/overview.png)

## The business problem

Operations staff answer questions like *"Can we ship 2,000 custom blue water bottles to Miami within 10 business days?"* by hand. The answer needs a legacy ERP, a carrier API, a product catalog and the warehouse stock. An AI assistant can do this work, but only if:
- it cannot run arbitrary queries or reach systems it was not given;
- it cannot grant itself permissions or act on instructions hidden in data;
- its prices, totals and dates come from deterministic code, not from the model;
- nothing that commits money happens without a human approval that cannot be replayed or altered.

## Solution overview

The LLM chooses tools and explains the results. Python domain code owns business rules, money (`Decimal`), authorization and state transitions.
- **Four MCP servers** wrap the business systems. Each exposes a small set of purpose-built tools with strict schemas and is its own OAuth resource server.
- **An agent** answers questions through those servers. It acts with the signed-in user's permissions, delegated per server.
- **A deterministic quotation workflow** computes the quote, and the platform persists it.
- **Purchase orders** go from draft, to a manager's approval bound to a payload digest, to idempotent execution in the ERP.
- **Background jobs** watch orders, stock, shipments and integrations, and raise alerts.
- **An operations dashboard** shows each role only what it may see. The API enforces the same limits.

| Assistant: a grounded quote | Approval: the manager sees the exact payload and its digest |
|---|---|
| ![Assistant answer with a quotation preview](docs/screenshots/assistant-quote.png) | ![Approval drawer with line items, total and SHA-256 digest](docs/screenshots/approval-review.png) |

Screenshots are taken from the running local stack by `make screenshots`. The data is the deterministic seed.

## Architecture

```mermaid
flowchart TB
    U[Browser: React dashboard<br/>OIDC + PKCE] --> API[FastAPI api<br/>runs the agent]
    API --> AG[Agent orchestrator<br/>scripted provider or Claude]
    AG -->|MCP Streamable HTTP<br/>one audience-bound token per server| INV[inventory-mcp] & ORD[orders-mcp] & LOG[logistics-mcp] & CAT[catalog-mcp]
    INV --> PG[(PostgreSQL 17)]
    ORD --> PG
    ORD -->|SOAP 1.1| ERP[legacy ERP simulator<br/>own PostgreSQL]
    LOG -->|REST| CAR[carrier simulator]
    CAT -->|GraphQL| GQL[catalog simulator]
    CAT -->|S3 API| S3[(SeaweedFS)]
    WK[Celery worker + beat<br/>same domain services, in process] --> RD[(Redis)]
    WK --> PG
    WK --> ERP & CAR
    KC[Keycloak<br/>realm as code] -. JWKS, token exchange .- API & INV & ORD & LOG & CAT
```

More diagrams are in [specs/ARCHITECTURE.md](specs/ARCHITECTURE.md): system context, authentication, tool invocation, quotation, approval, Kubernetes and trust boundaries.

### Integration architecture

| System | Protocol | Adapter | Notes |
|---|---|---|---|
| Inventory | SQL (PostgreSQL) | SQLAlchemy repository | Parameterized queries only; freshness reported as `data_as_of` / `stale_data` |
| Legacy ERP | SOAP 1.1 (WSDL, zeep) | `promoops.integrations.legacy_erp` | Strict response validation, size caps, scoped retries; read-through Redis cache with honest `retrieved_at` |
| Carrier | REST (OpenAPI) | `promoops.integrations.carrier` | Timeouts and stable error codes (`CARRIER_TIMEOUT`, `CARRIER_UNAVAILABLE`) |
| Catalog | GraphQL | `promoops.integrations.catalog` | Fixed documents only: the model never sends a query |
| Product assets | S3 API (SeaweedFS) | `promoops.integrations.object_storage` | Short-lived presigned links, verified before they are returned |

Every adapter maps upstream failures to stable error codes. The agent reports a failed dependency instead of guessing a value ([failure tests](tests/failure/), [runbooks](docs/runbooks/)).

## Key capabilities

- **18 MCP tools on four servers**, each with an input pattern or bounds and a typed output model. There are no generic tools (SQL, shell, URL, file path or free query).
- **OAuth 2.1 resource servers:** RFC 9728 metadata, RS256 against a pinned JWKS, exact issuer and an exclusive audience per server, per-tool scopes, and Host/Origin checks.
- **Delegation without token passthrough:** the API exchanges the user's token (RFC 8693) for one single-audience token per MCP server.
- **Deterministic quotes:** pricing tiers, decoration charges, freight per allocated warehouse, business-day calendar, verdict and an evidence digest.
- **Human approval:** separation of duties (approver ≠ requester), payload digest, amount and expiry checks, atomic state transitions.
- **Idempotent execution:** a unique execution claim per approval, and an explicit `EXECUTION_UNCERTAIN` state resolved by reconciliation against the ERP.
- **Durable audit** of every tool call that reaches the tool, every approval decision and every execution outcome (requests refused earlier are only logged), linked by correlation ID to the agent run that caused it.
- **Prompt-injection handling:** seeded data contains injection payloads. They are returned as data. The agent acts only within the user's own permissions: it cannot approve, and an approved order cannot be altered. It could still send an order a manager already approved earlier than intended (accepted risk R7S-05).
- **Operations:** Celery jobs with locks and deadlines, deduplicated alerts, a role-based React dashboard, Prometheus metrics, OpenTelemetry traces and Grafana.

## Technology stack

| Area | Choice |
|---|---|
| Language and tooling | Python 3.13, uv, Ruff, mypy (strict on `src/`) |
| MCP | Official MCP Python SDK 2.3.0 (`MCPServer`, stateless Streamable HTTP, protocol revision 2026-07-28) |
| API and domain | FastAPI, Pydantic, SQLAlchemy 2, Alembic |
| Data | PostgreSQL 17, Redis |
| Identity | Keycloak 26.4 (realm as code), OAuth 2.1 / OIDC, RFC 8693 token exchange |
| Agent | Provider abstraction: Anthropic (`claude-opus-5-5`) or a deterministic scripted provider |
| Simulators | SOAP 1.1 ERP (Starlette + lxml server with its own PostgreSQL; zeep client), REST carrier, GraphQL catalog, SeaweedFS (S3) |
| Jobs | Celery worker and beat |
| Frontend | React, TypeScript, Vite, TanStack Query and Table, Playwright |
| Observability | Prometheus, OpenTelemetry, Jaeger, Grafana |
| Deployment | Docker Compose, Helm, Kind, Argo CD, GitHub Actions, Terraform (AWS; validated, never applied) |

## Quick start

Prerequisites: Docker (with Compose v2), [uv](https://docs.astral.sh/uv/), GNU make, and Node.js 22+ for the dashboard tests. No API keys, cloud accounts or paid services are needed.

```bash
make bootstrap   # uv sync --frozen; create .env with freshly generated local-only secrets
make up          # build images; start the stack and wait until it is healthy
make seed        # deterministic synthetic data (idempotent)
make demo        # scripted end-to-end demonstration against the running stack
```

The whole sequence was run from a fresh `git clone` with no manual step ([project status](docs/PROJECT_STATUS.md)). `make down` stops the stack; `make clean` also deletes the volumes.

| Service | URL (bound to 127.0.0.1) |
|---|---|
| Operations dashboard | http://localhost:5180 |
| API (OpenAPI docs) | http://localhost:8000/docs |
| MCP servers | http://localhost:8101/mcp (inventory), 8102 (orders), 8103 (logistics), 8104 (catalog) |
| Keycloak | http://localhost:8180 (admin password in `.env`) |

## Local demonstration

- **`make demo`** runs a real MCP client with real Keycloak tokens through the main scenarios:
  - tool discovery and schemas;
  - allocation cases: single warehouse, split shipment, safety stock, insufficient stock, stale data, injection payload;
  - SOAP, REST, GraphQL and S3 tools, including upstream failures and injection text returned as data;
  - the deterministic quote for the primary question (FEASIBLE, 11,185.66 USD on the seed data);
  - refused calls: no token (401), a missing scope (403), a token for another server (401), invalid input, tools the agent was not given.
- **Drafting, approval and execution** are shown in the dashboard (below) and covered end to end by `make test-e2e` and `make test-web`.
- **`make agent`** asks the primary question through the agent. The default provider is scripted and deterministic; `PROMOOPS_AGENT_LLM_MODE=anthropic` uses Claude and needs an API key.
- **The dashboard** (http://localhost:5180): sign in as a synthetic user. Their shared password is `DEMO_USERS_PASSWORD` in your generated `.env`.

| User | Role | Pages |
|---|---|---|
| `olivia.ops`, `otto.ops` | operations manager | all; approve each other's purchase orders |
| `rita.rep` | sales rep (drafts purchase orders for assigned customers) | overview, assistant, inventory, orders, integrations |
| `sam.support` | support agent | overview, assistant, inventory, orders, integrations |
| `will.warehouse` | warehouse operator | overview, assistant, inventory, integrations |
| `andy.auditor` | auditor | overview, audit, integrations, LLM usage |

Demo scripts for 5-minute, 15-minute and deep-dive sessions, with expected results: [docs/demo/](docs/demo/DEMO_SCRIPT.md).

## MCP servers and tools

| Server | Tools | Scopes | Backed by |
|---|---|---|---|
| inventory-mcp | `check_stock_availability` | `inventory:read` | PostgreSQL |
| orders-mcp | `get_order_status`, `get_purchase_order`, `list_delayed_orders`, `create_purchase_order_draft`, `submit_purchase_order_for_approval`, `submit_approved_purchase_order`, `get_purchase_order_execution` | `orders:read`, `orders:draft`, `orders:request_approval`, `orders:execute` | Legacy ERP (SOAP) + PostgreSQL |
| logistics-mcp | `calculate_shipping_cost`, `estimate_delivery_date`, `track_shipment`, `list_shipment_exceptions` | `logistics:read` | Carrier (REST) + business calendar |
| catalog-mcp | `search_products`, `get_product_details`, `get_decoration_options`, `price_product`, `list_product_assets`, `get_product_asset_link` | `catalog:read` | Catalog (GraphQL) + S3 |

Contract tests assert the exact published tool set and schemas. Full contracts: [specs/MCP_CONTRACTS.md](specs/MCP_CONTRACTS.md). Compatibility and inspection: [MCP compatibility policy](docs/mcp/compatibility-policy.md).

## Authentication model

- **People** sign in to the dashboard through Keycloak (authorization code + PKCE). The API validates their token and its scopes.
- **The agent** never forwards the user's token. For each MCP server it exchanges it (RFC 8693) for one token whose only audience is that server, with only the scopes that server's tools need. Client scopes are role-gated, so an exchanged token never carries a scope the user's roles do not allow.
- **Background jobs** do not go through MCP: the worker calls the same domain services in process, read-only except for alerts and reconciliation.
- **Audience binding** uses Keycloak audience mappers, not the RFC 8707 `resource` parameter. This deviation from the MCP authorization flow is recorded in the ADR.
- **Every MCP server** checks, in order: token signature and issuer → audience → scope → ownership and state (for example, a sales rep may only draft for assigned customers). Hiding a tool from the model is never treated as a security control.

Details: [ADR-0004](docs/adr/0004-authentication-and-token-audiences.md), [authorization model](docs/security/authorization-model.md).

## Human approval workflow

```mermaid
sequenceDiagram
    participant R as Sales rep (via agent)
    participant O as orders-mcp
    participant M as Manager (dashboard)
    participant E as Legacy ERP
    R->>O: create_purchase_order_draft(quote_id)
    R->>O: submit_purchase_order_for_approval(draft_id)
    O->>O: store canonical payload + SHA-256 digest, amount, expiry
    M->>O: approve (approver ≠ requester), via the API
    R->>O: submit_approved_purchase_order(approval_id, idempotency_key)
    O->>O: recompute digest == approved digest; claim the execution once
    O->>E: SubmitPurchaseOrder
    alt timeout or lost response
      O->>O: EXECUTION_UNCERTAIN → reconciliation queries the ERP by client reference
    end
```

Approval and identity come from verified tokens and database state, never from tool arguments. Design: [ADR-0005](docs/adr/0005-human-approval-and-idempotent-execution.md).

## Security considerations

- **Threats covered:** token confusion, privilege escalation through the agent, confused deputy, prompt injection from business data, replayed or altered approvals, duplicate financial operations, SSRF, oversized requests, supply chain.
- **Tests:** JWT attacks, cross-audience tokens, missing scopes, ownership checks, schema rejection, approval tampering, concurrency on execution, log redaction and NetworkPolicies are covered by automated tests ([security test plan](docs/security/security-test-plan.md)).
- **Open issues are written down, not hidden.** The largest: every service still connects to PostgreSQL with the owner role, so a compromised pod could write approval rows directly. Refused MCP requests are logged but not stored in the durable audit table. See the [threat model](docs/security/threat-model.md) and [known limitations](docs/engineering-log/KNOWN_LIMITATIONS.md).
- Reporting: [SECURITY.md](SECURITY.md).

## Testing

```bash
make test           # unit, integration (Testcontainers PostgreSQL) and MCP contract tests
make test-e2e       # end to end against the running stack with real Keycloak tokens
make test-web       # Playwright through the real Keycloak login
make test-failure   # stops the ERP, carrier, Redis, Keycloak and PostgreSQL in turn and checks degradation and recovery
make perf           # closed-loop load test of MCP and API endpoints
make lint && make typecheck
```

| Suite | What is real |
|---|---|
| Unit | Domain rules, quote arithmetic, JWT attacks, schema rejection, redaction, orchestrator budgets |
| Integration | PostgreSQL 17 via Testcontainers, Alembic migrations, constraints, concurrency, REST API |
| Contract | A real uvicorn server and the MCP SDK client over Streamable HTTP |
| E2E / web | The containerized stack, real Keycloak tokens, a real browser |
| Failure | Real containers stopped and restarted |

The latest results, with the commands that produced them, are in [PROJECT_STATUS.md](docs/PROJECT_STATUS.md). Load-test and query-plan measurements are in [docs/performance/](docs/performance/RESULTS.md). They were measured on one laptop and are not capacity figures.

## Kubernetes deployment

```bash
make k8s-validate   # render the Helm chart and validate it with kubeconform (strict)
make k8s-up         # Kind cluster, local registry, images by digest, the whole platform (stop Compose first)
make k8s-smoke      # smoke tests against the cluster
make k8s-gitops     # hand the release to Argo CD, reconciling from a local Git mirror
make k8s-down
```

The chart ([infrastructure/helm/promoops](infrastructure/helm/promoops)) uses default-deny NetworkPolicies, Pod Security Admission `restricted`, non-root read-only containers, an HPA for the API and a migration Job. Values for a staging environment are included but have never been deployed. Details: [specs/DEPLOYMENT.md](specs/DEPLOYMENT.md).

## CI/CD and GitOps

- **GitHub Actions** ([.github/workflows](.github/workflows)):
  - `ci.yml`: lint, type check and tests; the dashboard build; Helm and Terraform validation; secret, dependency, configuration and image scans;
  - `e2e.yml`: the stack end to end;
  - `release.yml`: builds images and opens a promotion pull request, for pushes to `main` of this repository only.
- **GitOps:** Argo CD Applications in [infrastructure/gitops](infrastructure/gitops). A change and a rollback were demonstrated on Kind.
- **AWS:** Terraform modules for the network, EKS, RDS and ElastiCache, ECR and workload identity ([infrastructure/terraform](infrastructure/terraform)), checked with `make tf-validate`.
- **Scanning:** `make scan` runs gitleaks, pip-audit, npm audit and Trivy. Base images are pinned by digest.
- **Status on GitHub (2026-12-14):** both `ci` (728 tests) and `e2e` (56 passed and 15 skipped against the full stack, plus 10 Playwright tests) pass. The first `e2e` run failed on a Docker Compose difference on the runner (beat healthcheck), and the fix is recorded in the changelog. The release workflow is disabled, so no image has been published. Terraform has never been applied.

## Observability

`make obs-up` starts Prometheus (:9090), Jaeger (:16686) and Grafana (:3000) and turns tracing on.
- Every service exports Prometheus metrics with closed label sets.
- One agent run produces one trace across the API and the MCP servers, through an exporter that redacts arguments.
- A provisioned Grafana dashboard covers tool calls, errors, latency, jobs and LLM usage.
- Runbooks cover ERP, carrier, database, worker, authorization and uncertain-execution incidents: [docs/runbooks](docs/runbooks/).

## Known limitations

The main ones (full list in [KNOWN_LIMITATIONS.md](docs/engineering-log/KNOWN_LIMITATIONS.md)):
- All services share the database owner role (no per-service roles yet).
- Refused MCP requests are not in the durable audit table.
- There is no rate limiting per user or per client.
- The paid live-LLM test has not been run. Demonstrations use the deterministic scripted provider.
- The release workflow is disabled on GitHub; the AWS environment has never been created.
- Performance figures come from one laptop.

## Reviews and contributions

- This is a personal portfolio project. It does not accept outside contributions.
- Each implementation phase (1–7b) was checked by an independent review pass. The findings, their fixes and anything left open are recorded in [docs/reviews/](docs/reviews/).
- No human code review is recorded yet.
- Defects found during development and how they were fixed: [FAILURES_AND_FIXES.md](docs/interview/FAILURES_AND_FIXES.md).

## Documentation

- **Specs:** [PRD](specs/PRD.md) · [Architecture](specs/ARCHITECTURE.md) · [MCP contracts](specs/MCP_CONTRACTS.md) · [Data model](specs/DATA_MODEL.md) · [API](specs/API_CONTRACTS.md) · [Security](specs/SECURITY.md) · [Tests](specs/TEST_STRATEGY.md) · [Deployment](specs/DEPLOYMENT.md) · [Acceptance criteria](specs/ACCEPTANCE_CRITERIA.md) · [Feature specs](specs/features/)
- **Decisions:** [ADRs](docs/adr/)
- **Security:** [threat model](docs/security/threat-model.md) · [authorization model](docs/security/authorization-model.md) · [security test plan](docs/security/security-test-plan.md)
- **Operations:** [runbooks](docs/runbooks/) · [performance](docs/performance/RESULTS.md) · [database](docs/performance/DATABASE.md)
- **Process:** [project status](docs/PROJECT_STATUS.md) · [traceability matrix](docs/requirements-traceability-matrix.md) · [reviews](docs/reviews/) · [changelog](docs/engineering-log/CHANGELOG.md)
- **Demo and interview material:** [demo](docs/demo/) · [technical walkthrough](docs/interview/TECHNICAL_WALKTHROUGH.md) · [trade-offs](docs/interview/ENGINEERING_TRADEOFFS.md)
- **Research:** [industry research](docs/research/) · [technical standards](docs/research/technical-standards.md)

## Roadmap

| Phase | Content | Status |
|---|---|---|
| 0 | Research, specs, ADRs, threat model | Done |
| 1 | Secure MCP vertical slice (inventory) | Done, independently reviewed |
| 2 | SOAP ERP, REST carrier, GraphQL catalog, S3 assets, and their MCP servers | Done, independently reviewed |
| 3 | Agent orchestration, budgets, cost tracking, deterministic quotes | Done, independently reviewed |
| 4 | Browser SSO, delegation, PO drafts, human approval, idempotent execution | Done, independently reviewed |
| 5 | Background jobs, alerts, cache, React dashboard, Playwright | Done, independently reviewed |
| 6 | Observability; Helm, Kind, Argo CD; GitHub Actions, Terraform, scanning | Done, independently reviewed; CI runs on GitHub; release disabled; never applied to AWS |
| 7 | Hardening, failure injection, performance (7a); README, demo and interview material (7b) | Done, independently reviewed |
