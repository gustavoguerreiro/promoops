# Technical walkthrough

A guided tour of the code, in the order a reviewer would want it: one request followed from the browser to the ERP and back. Each stop names the file, what to show and the one point to make. About 30 minutes; skip stops to fit the time.

## Setup
`make up && make seed && make jobs`, and the dashboard at http://localhost:5180. Keep an editor open on the repository.

## 1. The question arrives (API)
- **File:** `src/promoops/api/agent_routes.py`.
- **Show:** `POST /api/v1/agent/runs`:
  - the body is bounded (2,000 characters; 64 KiB at the middleware, `src/promoops/http_middleware.py`);
  - a human token with `agent:run` is required;
  - concurrent runs are capped per user.
- **Point:** the API authenticates the *user*. The agent will never hold a token with more power than this user.

## 2. Delegation
- **File:** `src/promoops/agent/delegation.py`, then `src/promoops/agent/toolbox.py`.
- **Show:** the RFC 8693 exchange, one token per MCP server, whose only audience is that server and whose scopes are only what that server's tools need (orders-mcp gets `orders:read`, and the draft, approval-request and execute scopes only when the user's roles allow them).
- **Point:** least privilege per call. A warehouse operator's run gets no orders token at all (`tests/e2e/test_delegation_e2e.py`).

## 3. The loop
- **File:** `src/promoops/agent/orchestrator.py`.
- **Show:** the manual tool-use loop:
  - budgets on turns, tool calls, tokens, cost and time;
  - the allowlist of tools the model may see;
  - parallel tool calls;
  - every step recorded;
  - the run closed on cancellation (R7A-07).
- **Point:** the provider is behind an interface (ADR-0006): `scripted` for tests and demos, `anthropic` for real use.

## 4. An MCP server
- **File:** `src/promoops/mcp_servers/inventory/server.py`, then `src/promoops/mcp_servers/common.py`.
- **Show:**
  - the tool's typed input (SKU pattern, bounded quantity) and output models;
  - `resource_server_auth` (RFC 9728 metadata);
  - `AuditedToolRunner`: scope check, deadline, audit row, opaque internal errors.
- **Point:** the server enforces everything. Client-side tool filtering is not a control.

## 5. Domain rules
- **File:** `src/promoops/inventory/domain.py`.
- **Show:**
  - available-to-promise;
  - safety stock that normal orders never consume;
  - single warehouse first, then split;
  - explicit outcomes that need a human.
- **Point:** pure functions, unit-tested exhaustively, with no I/O.

## 6. A legacy integration
- **File:** `src/promoops/integrations/legacy_erp.py`.
- **Show:**
  - zeep hardened against XXE;
  - the WSDL never fetched at runtime;
  - timeouts, scoped retries, size caps;
  - stable error codes;
  - `trust_env=False`.
- **Point:** an adapter is where untrusted bytes become typed data. It is the most defensive code in the repository.

## 7. The quote
- **File:** `src/promoops/quoting/service.py`.
- **Show:** the workflow re-reads the evidence (price, product, stock, freight), computes in `Decimal` on the shared business calendar, and stores the quote with an evidence digest.
- **Point:** the model asked for a quote; code produced it. The grounding check (`src/promoops/agent/grounding.py`) flags any figure the model invents.

## 8. Draft, approval, execution
- **Files:** `src/promoops/purchasing/service.py`, `src/promoops/purchasing/execution.py`.
- **Show:**
  - the canonical payload and its digest;
  - the conditional `UPDATE … WHERE status='PENDING'` for decisions;
  - claim-before-send;
  - the outcome mapping, including `EXECUTION_UNCERTAIN`;
  - the reconciler.
- **Point:** this is the part that moves money. Every race has a test (`tests/integration/test_execution.py`: five identical concurrent calls send once).

## 9. Operations
- **Files:** `src/promoops/monitoring/jobs.py` and `rules.py`, then the dashboard (`web/src/`).
- **Show:** locks, deadlines, dedupe keys, alerts resolved only by complete scans, the dashboard's per-role pages.
- **Point:** the same services again: jobs call `OrdersService`, not the ERP directly.

## 10. Proof
- **Tests:**
  - `make test` runs the unit, integration (real Postgres via Testcontainers) and contract suites;
  - `make test-e2e` and `make test-web` run against the real stack and Keycloak;
  - `make test-failure` stops containers.
- **Performance and operations:** `docs/performance/`, Grafana and Jaeger (`make obs-up`), Kubernetes (`make k8s-up`, `make k8s-smoke`).
- **Honesty:** `docs/engineering-log/KNOWN_LIMITATIONS.md` and the review records in `docs/reviews/`.
