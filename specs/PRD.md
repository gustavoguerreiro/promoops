# PRD — PromoOps: Secure AI Integration Platform

Status: **Specified** (Phase 0). Owner: project maintainer. Last updated: 2026-12-10.

## 1. Problem statement

Employees of a promotional products supplier answer operational questions by hand, by checking several systems. Typical questions:
- "Can we ship 2,000 blue bottles to Miami in 10 business days?"
- "Why hasn't PO-10245 shipped?"

The systems involved are a legacy ERP (SOAP), a carrier API (REST), a catalog service (GraphQL), PostgreSQL and object storage.

An AI assistant could answer these questions, but only if it can reach those systems **safely**:
- No raw SQL, no arbitrary URLs, no self-granted permissions.
- No financial action without a human.
- Business numbers come from deterministic code, never from the model.

## 2. Users and roles

| Role | Needs |
|---|---|
| Sales representative | Stock checks, quotes, PO drafts |
| Customer support | Order status, shipment tracking, customer history (own customers only) |
| Warehouse operator | Stock levels, low-stock lists |
| Operations manager | Everything above, plus approving PO execution |
| Security auditor | Read-only audit trail |
| Monitoring agent (machine) | Scheduled read-only checks that raise alerts |

## 3. Goals

1. MCP servers expose narrowly scoped, typed, authenticated business tools.
2. An agent orchestrator uses those tools through real MCP clients to answer the primary scenario (PRD §5).
3. Authorization, approvals and idempotency hold **even if the model is compromised by prompt injection**.
4. Everything runs locally with synthetic data and without paid services. A real LLM is optional.

## 4. Non-goals

- Not a reproduction of HIT systems.
- No PromoStandards conformance claims.
- No real orders, carriers or cloud deployments.
- No autonomous financial decisions.

## 5. Primary scenario

> "I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?"

Expected outcome: a grounded answer with SKU, stock per warehouse, decoration and production estimate, shipping cost and ETA, a deterministic quote, a feasibility verdict, data freshness, assumptions and risks, and an offer to draft a PO. When data is missing, the answer reports uncertainty instead of inventing figures.

## 6. Functional requirements by phase

| ID | Requirement | Phase |
|---|---|---|
| FR-01 | Check stock availability for a SKU and quantity across warehouses, with an allocation plan and freshness metadata | 1 |
| FR-02 | Discover and invoke inventory tools over Streamable HTTP with OAuth bearer tokens | 1 |
| FR-03 | REST endpoint exposing the same availability capability to non-agent consumers | 1 |
| FR-04 | Order status and PO retrieval from a simulated SOAP ERP | 2 |
| FR-05 | Shipping cost, ETA and tracking from a simulated REST carrier | 2 |
| FR-06 | Product search, variants, decoration options and pricing from a simulated GraphQL catalog | 2 |
| FR-07 | Artwork and spec documents via S3-compatible storage with short-lived signed URLs | 2 |
| FR-08 | Agent orchestration with Anthropic and a deterministic fake provider; budgets; usage and cost tracking | 3 |
| FR-09 | Deterministic quotation (tiers, decoration, setup, shipping) | 3 |
| FR-10 | PO draft → approval request → human approval → idempotent execution → reconciliation | 4 |
| FR-11 | Browser SSO (Auth Code + PKCE) and resource-level access control | 4 |
| FR-12 | Background monitoring jobs producing operational alerts | 5 |
| FR-13 | Operations dashboard: overview, assistant, inventory, orders, approvals, audit, integrations, LLM usage | 5 |
| FR-14 | Helm, Kind, Argo CD, Terraform (validated only), CI | 6 |
| FR-15 | CRM: customer profile, customer-scoped history, support tickets | after 5 |

## 7. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-01 | Every MCP tool has typed input with explicit bounds, a typed output schema, defined errors and side effects, an authorization requirement, a timeout and tests |
| NFR-02 | No generic tools: no SQL, no shell, no arbitrary HTTP, no filesystem paths |
| NFR-03 | Tokens validated for signature (RS256 allowlist), `iss`, `aud`, `exp`, `nbf` and scopes. JWKS cached, with rate-limited refresh |
| NFR-04 | Money in `NUMERIC` with an explicit currency. Timestamps in UTC |
| NFR-05 | Structured JSON logs with a correlation ID. No secrets or tokens in logs |
| NFR-06 | Core tests run without network access to paid services, using real PostgreSQL via Testcontainers |
| NFR-07 | `p95 < 200 ms` for `check_stock_availability` on the seed dataset, locally. This is a **target**, to be measured in Phase 7, not claimed now |

## 8. Success criteria

See [ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md). The minimum credible deliverable is Phase 1 done to the Definition of Done in [`../CLAUDE.md`](../CLAUDE.md).
