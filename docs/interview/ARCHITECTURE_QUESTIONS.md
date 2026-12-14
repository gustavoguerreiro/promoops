# Architecture questions

**1. Walk me through the architecture in two minutes.**
- **Systems and servers:** four simulated business systems (SQL inventory, a SOAP legacy ERP, a REST carrier, a GraphQL catalog), plus S3 object storage. Each sits behind its own MCP server.
- **Agent:** runs inside the API, exchanges the user's token for one token per server, and calls tools.
- **Workflows:** deterministic Python computes quotes and owns drafts, approvals and execution.
- **Background:** Celery jobs watch stock, orders, shipments and integrations, and raise alerts. A React dashboard shows them to humans.
- **Shared:** the platform services share one image (the simulators and the dashboard have their own) and one Helm chart.
- **Where:** `specs/ARCHITECTURE.md`, `docs/demo/DEMO_SCRIPT.md`.

**2. Where do the business rules live?**
- In services (`src/promoops/<domain>/service.py`) and pure domain modules. MCP tools and API routes are thin transports that call the same services.
- Services never import transports; the Phase 7a review checked this across the repository (`docs/reviews/phase-7a-review.md`).

**3. What does the LLM decide, and what does it never decide?**
- **It decides:** which tools to call, and how to explain the results.
- **It never decides:** prices, totals, delivery dates, stock allocation, authorization or state transitions. Those come from code, verified tokens and database state.
- If the model writes a figure that is not in trusted evidence, the grounding check flags it.

**4. How does a quote become a purchase order in the ERP?**
1. Quote (code-computed, stored with an evidence digest).
2. Draft (only from your own quote, for an assigned customer).
3. Approval request, with a canonical payload and digest.
4. A different manager approves; the digest is checked.
5. Execution claims a row before sending, so a retry never sends twice.
6. The ERP responds: `SUBMITTED`, `REJECTED`, `NOT_SENT` or `EXECUTION_UNCERTAIN`.
7. Reconciliation resolves the uncertain ones by client reference.

ADR-0005, specs 4b and 4c.

**5. What happens when the ERP times out after committing?**
- The execution becomes `EXECUTION_UNCERTAIN` and is never re-sent.
- The reconciliation job looks the order up by its client reference. It concludes `SUBMITTED` if found, or `NOT_SENT` after a grace period if not, and escalates repeated misses to `NEEDS_ATTENTION` for a person.
- The simulator has a fixture customer that commits and then hangs, to test exactly this.

**6. How do the background jobs avoid running twice?**
- A Redis lock per job, with compare-and-delete, and a deadline below the lock TTL.
- Abandoned runs are swept. Alerts are upserted by dedupe key, and only complete scans resolve them, so a truncated scan never closes an alert it did not see.

**7. How does it degrade when a dependency fails?**
- Measured by `make test-failure`:
  - **ERP down:** order routes return a stable 503, inventory keeps working, and an alert is raised and later resolved.
  - **Carrier down:** the agent answers without a quote.
  - **Redis down:** the cache is bypassed.
  - **Keycloak down:** existing tokens still work.
  - **Postgres down:** readiness is 503 and liveness stays 200.
- `docs/demo/DEMO_SCENARIOS.md`.

**8. How does it scale?**
- MCP servers and the API are stateless (Streamable HTTP without sessions); the Helm chart adds HPAs where they are meaningful.
- **Known limits:** agent-run caps are per process (R7S-04), and history tables have no retention (R5-14).
- **Measured:** NFR-07 is met with p95 77–110 ms at 8 concurrent clients on one laptop. That is not a capacity claim.

**9. How is it deployed?**
- **Locally:** Compose (16 services).
- **Kubernetes:** one Helm chart on Kind with default-deny NetworkPolicies, PSA restricted and images by digest. Argo CD reconciles from Git; a change and a rollback were demonstrated.
- **AWS:** Terraform (private EKS, RDS, ElastiCache, S3) is validated but never applied.
- **CI/CD:** GitHub Actions workflows are written and linted, but have not run, because nothing has been pushed.

**10. What would you change with hindsight?**
- **Database roles:** least-privilege roles from day one. Deferring them made each later phase raise the stakes (R7S-02).
- **Audit:** durable auditing of refused requests at the transport, designed in from the start (M-1).
- **Measurement:** measure earlier. The overview's seven sequential queries were found only by the first load test (D-32).

**11. Why simulators instead of real integrations?**
- Safety (no real HIT or PromoStandards endpoints), determinism, and failure modes on demand.
- The simulators validate against the same contracts the adapters use (a WSDL with XSD, JSON schemas, a GraphQL schema), so the adapters are honest about the wire format.
