# Demo script

Three formats of the same story: **an AI assistant that can help operations staff without being trusted.**
- [5 minutes](#5-minute-demo)
- [15 minutes](#15-minute-demo)
- [Deep dive](#deep-dive-30-45-minutes)

Every step below uses the local stack and synthetic data. Expected output for each step is in [EXPECTED_RESULTS.md](EXPECTED_RESULTS.md). The scenarios behind them are in [DEMO_SCENARIOS.md](DEMO_SCENARIOS.md).

## Before any demo (10 minutes, once)
```bash
make bootstrap && make up && make seed && make jobs   # 16 services healthy; alerts raised
make obs-up                                           # optional: Prometheus, Jaeger, Grafana, tracing on
```
- Open in the browser: the dashboard http://localhost:5180, Grafana http://localhost:3000, Jaeger http://localhost:16686.
- The demo users share the password `DEMO_USERS_PASSWORD` from your `.env`. Never show the `.env` on screen.
- Use two browser profiles (or one private window), because separation of duties needs two managers signed in at once.
- **Fallback:** if anything is not healthy, `make clean && make up && make seed` takes about 5 minutes. Keep a terminal with `make demo` output ready as a backup.

## 5-minute demo
Goal: show that the agent is useful **and** contained.

1. **The question (1 min).**
   - Sign in as `rita.rep` → Assistant.
   - Ask: *"Can we ship 2,000 customized blue water bottles to Miami within 10 business days?"*
   - Point at the answer: stock allocation across warehouses, decoration lead time, freight, the delivery date and a quote card.
   - Say: **"Every number on that card was computed by Python, not by the model."**
2. **Draft, not order (1 min).**
   - Pick customer C1001 → *Draft purchase order*. The answer shows `PENDING` and an approval request ID.
   - Say: the agent can draft only from its own quote, for a customer the rep is assigned to. It cannot approve; it can only send an order that a manager has already approved.
3. **Human approval (1.5 min).**
   - In the second profile, sign in as `otto.ops` → Approvals. Open the request: the lines and freight are exactly the quote.
   - Approve. Say: the approval is bound to a digest of the payload. If anything changes, the approval no longer matches.
   - Optional: as `olivia.ops`, draft a purchase order from her own quote in the Assistant, then open that request in Approvals. The *Approve* button is locked (separation of duties).
4. **Audit (1 min).**
   - Sign in as `andy.auditor` → Audit. Show the tool calls of that run: who, which client, which tool, outcome and latency, all linked by one correlation ID.
5. **Close (30 s).** "Four MCP servers, one per system; one scope per tool; tokens that work on exactly one server. The model chooses tools; the code decides."

## 15-minute demo
The 5-minute demo, plus:

6. **The attack surface is narrow (3 min).** In a terminal, `make demo`. Walk through:
   - step 5: an SQL-shaped argument is rejected by the input schema;
   - steps 6–7: no token → 401; a token without the scope → 403;
   - step 14: the inventory token is replayed against orders-mcp → rejected (exclusive audience);
   - step 25: a model that *obeys* a prompt injection is contained: the hidden tool and the non-existent tool it reaches for are refused (`UNKNOWN_TOOL`), its invented figures are flagged, and no quote is stored.
7. **Legacy integration (2 min).** As `olivia.ops` → Orders:
   - filter delayed orders;
   - open PO-10246 (a split PO with one factory order on proof hold), then the shipment timeline.
   - Say: this data comes from a SOAP ERP with a legacy schema, translated and validated at the adapter.
8. **Operations view (2 min).** Overview and Integrations:
   - alerts raised by the background jobs (low stock, delayed orders, shipment exceptions);
   - integration health with recent checks.
9. **Observability (2 min).** Optional, needs `make obs-up`.
   - Grafana → *PromoOps operations*: tool calls by outcome, latency, integration health, LLM tokens and cost.
   - Jaeger → one trace for the agent run, across the API and four MCP servers.
10. **Failure handling (1 min).** Tell, don't show live: `make test-failure` stops the ERP, the carrier, Redis, Keycloak and Postgres one at a time, and asserts degraded behaviour and recovery. Show its last output, or `docs/performance/RESULTS.md` for the measured latency.

## Deep dive (30–45 minutes)
For a technical interviewer. Pick the threads they care about:

| Thread | Show | Where |
|---|---|---|
| Authorization chain | token → exclusive audience → per-tool scope → ownership/state | `src/promoops/security/`, `src/promoops/mcp_servers/common.py`, `tests/e2e/test_keycloak_e2e.py` |
| Delegation | RFC 8693 token exchange: the agent acts with the user's roles, never more | `src/promoops/agent/delegation.py`, `tests/e2e/test_delegation_e2e.py`, ADR-0004 |
| Money | Decimal everywhere, half-up rounding, the quote digest | `src/promoops/quoting/`, `src/promoops/catalog/` |
| Approval and execution | digest-bound approval, idempotent execution, reconciliation of unknown outcomes | specs 4b and 4c, `src/promoops/purchasing/`, ADR-0005 |
| Agent safety | allowlist, budgets, grounding check, prompt-injection containment | spec 3, `src/promoops/agent/` |
| Kubernetes | Helm chart, NetworkPolicies proved by a counter-test, Argo CD change and rollback | `make k8s-up && make k8s-smoke && make k8s-gitops-demo` (stop Compose first; about 15 minutes) |
| Performance | NFR-07 measured; the overview fixed by measuring before and after | `docs/performance/` |
| What went wrong | real defects and their fixes | `docs/interview/FAILURES_AND_FIXES.md` |

## Things not to claim during a demo
- Nothing here has run in a real cloud account or in GitHub Actions. Terraform is validated only; the workflows have not run.
- The default agent is **scripted**, not an LLM. Say so. The Claude provider (`PROMOOPS_AGENT_LLM_MODE=anthropic`) needs an API key and costs money.
- Performance figures are from one laptop (`docs/performance/RESULTS.md`).
