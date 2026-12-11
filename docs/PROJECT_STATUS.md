# Project Status

Last updated: 2026-12-10.

## Current phase
**Phase 4 in progress.**
- **Done:** 4a (identity and delegation) and 4b (PO drafts and human approvals). Both are Locally verified, Independently reviewed (`docs/reviews/phase-4a-review.md`, `phase-4b-review.md`), and committed.
- **Next: 4c:** execution in the ERP with idempotency, `EXECUTION_UNCERTAIN` and reconciliation.
- Human review is pending for everything.

## Completed capabilities
- **MCP servers (14 tools in total):**
  - **inventory-mcp** (1 tool);
  - **orders-mcp** (3 tools, legacy SOAP ERP);
  - **logistics-mcp** (4 tools, carrier REST + business calendar);
  - **catalog-mcp** (6 tools: GraphQL catalog, Decimal pricing, product assets with verified short-lived links).
  - All four share the same plumbing: OAuth resource server, exclusive audience, per-tool scopes, audited tool runner.
- **Agent (Phase 3, `src/promoops/agent`, `src/promoops/quoting`):**
  - **Loop:** a manual tool-use loop over real MCP clients, one single-scope token per server (Keycloak client `promoops-agent`).
  - **Tool exposure:** an allowlist. The asset-link tool is hidden from the model.
  - **Providers:** Anthropic (`claude-opus-5-5`, adaptive thinking, refusal fallbacks, prompt caching), and a scripted provider that is simulated, with no LLM.
  - **Guards:** budgets on turns, tool calls, tokens, estimated cost and time; a grounding check.
  - **Quote:** the deterministic `quoting__prepare_fulfillment_quote` workflow (Decimal, shared business calendar, evidence digest) persists quotes.
  - **Record:** every run and step is stored (`agent_runs`, `agent_steps`) and linked to the servers' audit rows by correlation ID.
  - **CLI:** `make agent`.
- **Integrations:** SQL, SOAP, REST, GraphQL and S3. Each adapter has strict response validation, size caps, scoped retries and stable error codes.
- **Data:** migrations 0001–0005; deterministic seeds for the app DB, the ERP and object storage.
- **Stack:** 12-service compose stack, hardened. Keycloak realm with four resource scopes and three clients. Demo steps 1–25.

## Latest verified results (2026-12-11, Windows 11, Docker Desktop, Python 3.13.0)
| Check | Result |
|---|---|
| `make lint` / `make typecheck` | clean / clean (102 files) |
| `make test` | **591 passed**, 51 deselected (E2E + live), coverage 86% |
| `make up` + `make seed` | all services healthy; 7 customer assignments |
| `make test-e2e` | **50 passed** (real users, exchange, drafting via the agent, approvals via the API) |
| `make demo` | complete, steps 1–25 |
| `pytest -m live_llm` | **not run**: paid; Gustavo declined for now (2026-12-11) |

## In progress
- **4c. Execution**, not started:
  - ERP WSDL and simulator `SubmitPurchaseOrder` + `FindOrderByClientReference`, idempotent by `client_reference`, with a commit-then-timeout trigger;
  - orders-mcp `submit_approved_purchase_order(approval_id, idempotency_key)` [`orders:execute`]:
    - recompute the digest from the draft and compare it with the stored digest and payload (review R4b-11);
    - `po_executions UNIQUE(approval_id)`; the same key with a different payload → 409;
    - ERP timeout after send → `EXECUTION_UNCERTAIN`;
  - reconciliation job (ADR-0005).
- **Resume here:** write `specs/features/4c-execution-reconciliation.md`, then implement 4c.

## Remaining tasks (next phases)
- Phase 4: browser SSO, token exchange, PO drafts, approvals, idempotent execution, reconciliation, `audit_events`, least-privilege DB roles.
- Phases 5–7: see `specs/PRD.md` §6 and README roadmap.

## Blockers
- None for Phase 2.
- Phase 6 needs `kind`, `helm` and `terraform`, which are not installed on the dev machine (`kubectl` 1.36 is present).

## Unresolved defects and risks (from `docs/reviews/phase-1-review.md`)
- **M-1:** requests rejected at the transport or schema layer are not durably audited (Phase 4).
- **L-2:** services connect as the Postgres superuser (Phase 4).
- **I-4:** unauthenticated Swagger UI loads JS from a CDN (Phase 6).

## Decisions awaiting human review
ADR-0001 (single distribution), ADR-0004 (scope-bound audience instead of RFC 8707), stale-data allocation policy (avoid vs. only flag warehouses with stale data), audit fail-open for reads, repository license.

## Next recommended action
1. Phase 4: write the spec before any code:
   - Keycloak users and roles, and browser SSO (Auth Code + PKCE) for the API;
   - token exchange so the agent acts for a user;
   - `create_purchase_order_draft(quote_id)`, which recomputes the quote from its stored evidence;
   - approval requests bound to a payload digest, approved by a human (approver ≠ requester);
   - idempotent execution with `EXECUTION_UNCERTAIN` and reconciliation against the ERP (ADR-0005).
2. Gustavo: approve (or not) one paid `live_llm` run, and review the security-sensitive files of Phases 1–3.
