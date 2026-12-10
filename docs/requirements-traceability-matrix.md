# Requirements Traceability Matrix

Source requirements: [`research/job-description-analysis.md`](research/job-description-analysis.md). Last updated: 2026-12-10 (end of Phase 1).

Status vocabulary (CLAUDE.md): Planned · Specified · In progress · Implemented–not verified · Locally verified · Independently reviewed · Human-reviewed (only when confirmed by Gustavo) · Blocked · Deferred.

"Locally verified" means the listed tests or commands were executed on the development machine (Windows 11, Docker Desktop) with the recorded result in `docs/PROJECT_STATUS.md`. It does **not** mean deployed, and it does not mean CI ran.

| JD req. | Classification | Proposed implementation | Evidence | Status |
|---|---|---|---|---|
| R-01 Build MCP servers end to end (tools, schemas, auth, tests) | Job responsibility | inventory-mcp with `check_stock_availability`; typed input and output schemas; OAuth resource server; unit, contract and E2E tests | `src/promoops/mcp_servers/inventory/server.py`, `specs/MCP_CONTRACTS.md`, `tests/contract/test_inventory_mcp_contract.py`, `tests/e2e/test_keycloak_e2e.py` | Independently reviewed (Phase 1 scope; see `docs/reviews/phase-1-review.md`) |
| R-02 Containerize; deploy to Kubernetes via CI/CD | Job responsibility | Dockerfile (non-root, multi-stage), compose; Helm, Kind, GitHub Actions, Argo CD in Phase 6 | `Dockerfile`, `docker-compose.yml`. `make up` ran with all services healthy | Containers: Locally verified. K8s/CI/CD: Planned |
| R-03 Maintain MCP servers through spec changes | Job responsibility | Pinned SDK; compatibility policy; legacy-protocol contract test | `docs/mcp/compatibility-policy.md`, `test_legacy_protocol_client_still_supported`, `test_client_negotiates_current_protocol` | Locally verified |
| R-04 Backend APIs and background jobs | Job responsibility | FastAPI `/api/v1/inventory/availability` sharing the service with MCP; Celery jobs in Phase 5 | `src/promoops/api/app.py`, `tests/integration/test_api.py` | API: Locally verified. Jobs: Planned |
| R-05 SQL, legacy ERP, REST, SOAP, GraphQL, cloud storage | Job responsibility | PostgreSQL (Phase 1); SOAP legacy ERP with its own legacy schema and a zeep adapter (2a); REST carrier, GraphQL catalog and S3 (2b–2d) | `src/promoops/integrations/legacy_erp.py`, `integrations/legacy-erp/`, `tests/integration/test_legacy_erp_adapter.py`, `tests/contract/test_orders_mcp_contract.py` | SQL, SOAP, REST, GraphQL and S3-compatible storage: Locally verified and Independently reviewed (`docs/reviews/phase-2a/2b/2c/2d-review.md`) |
| R-06 Spec before code | Job responsibility / engineering practice | `specs/*`, ADRs written before the Phase 1 code; spec updated when the code changed it (e.g. `REQUIRES_SPLIT_SHIPMENT`) | `specs/`, `docs/adr/`, `docs/engineering-log/CHANGELOG.md` | Locally verified (process evidence) |
| R-07 Delegate to AI agents; review carefully | Job responsibility | Two independent reviewer subagents plus a mutation check; findings verified and fixed with regression tests | `docs/reviews/phase-1-review.md` | Independently reviewed. **Human review pending** |
| B-03 HTTP APIs with auth, validation, errors, logs | Basic qualification | JWT validation, Pydantic validation, RFC 9457 errors, JSON logs with correlation IDs | `src/promoops/api/app.py`, `src/promoops/http_middleware.py`, `src/promoops/log.py`, API tests | Locally verified |
| B-04 Good SQL; read others' schemas | Basic qualification | Constrained schema, indexes, statement timeout, model and migration parity test; legacy ERP schema in Phase 2 | `database/migrations/versions/0001_*.py`, `test_models_match_migrations`, `test_statement_timeout_applies` | Phase 1 part: Locally verified. Legacy schema: Planned |
| B-05 Containers, Git, PRs, CI | Basic qualification | Git repo initialised locally; CI workflows in Phase 6 | — | Containers: Locally verified. CI: Planned |
| B-06 Automated tests for each change | Basic qualification | 461 automated tests + 21 E2E, with mutation checks on security, integrity and money logic | `tests/` | Locally verified |
| B-07 LLM API, tool calls, prompts, tokens, cost | Basic qualification | Agent orchestration with Anthropic + scripted provider, budgets, cost tracking (Phase 3) | ADR-0006 | Specified |
| D-01 Built an MCP server or client | Desired | Four servers (inventory, orders, logistics, catalog) on shared plumbing + typed SDK client | `src/promoops/clients/inventory_mcp.py`, `src/promoops/demo.py` | Locally verified |
| D-02 OAuth 2, SSO, JWT; secrets in a secure store | Desired | Keycloak realm-as-code, client credentials, audience-bound tokens; generated local secrets; AWS Secrets Manager in Phase 6; browser SSO in Phase 4 | `infrastructure/keycloak/promoops-realm.json`, `scripts/bootstrap/init_env.py`, E2E tests | JWT/OAuth machine flow: Locally verified. SSO and secret store: Planned |
| D-03 Control which actions an agent can do | Desired | Narrow tools, per-server audience, per-tool scope check, no generic tools; approvals in Phase 4 | `test_tool_discovery_exact_set_and_schemas`, `tests/unit/test_inventory_tool_authz.py` | Phase 1 part: Locally verified |
| D-04 Kubernetes + GitOps | Desired | Helm, Kind, Argo CD | — | Planned (kind, helm and terraform are not installed on the dev machine) |
| D-05 Legacy ERP integration | Desired | SOAP 1.1 doc/literal ERP simulator shaped after public PromoStandards Order Status 1.0.0; legacy schema translation; retries, timeouts, fault mapping | `specs/features/2a-legacy-erp-orders.md`, ADR-0007, the tests above | Locally verified |
| D-06 Major cloud platform | Desired | AWS Terraform (validated only) | — | Planned |
| D-07 Task queues, caches, async Python | Desired | Fully async I/O path in Phase 1; Celery and Redis in Phase 5 | async SQLAlchemy / httpx / MCP | Async: Locally verified. Queue/cache: Planned |
| D-08 Simple internal tools with a modern frontend | Desired | React + TypeScript dashboard | — | Planned |
| D-09 Chat bot / CRM / voice | Desired | Agent chat (Phase 3), CRM (later) | — | Planned |
| D-10 Uses AI coding agents daily | Desired | Delegation to coding and reviewer agents, with findings verified before acceptance | `docs/reviews/phase-1-review.md` | Evidence recorded |
| D-11 Distribution / manufacturing / warehouse domain | Desired | ATP, safety stock, split shipment, staleness rules; order lifecycle and delay rule; freight quotes and business-day delivery promises | `src/promoops/inventory/domain.py`, `docs/research/business-domain.md` | Locally verified |
| P-02 Working demo, not slides | Engineering practice | `make bootstrap && make up && make seed && make demo` | Demo transcript in `docs/engineering-log/CHANGELOG.md` | Locally verified |
| P-03 Test and review all code | Engineering practice | Tests + independent reviews + mutation check | `docs/reviews/phase-1-review.md` | Independently reviewed |
