# Engineering trade-offs

Each entry: what was chosen, what it cost, what was rejected, and when the decision should be revisited. Sources are the ADRs, specs and review records named in each entry.

## Architecture
**One MCP server per business system, not one server with every tool** (ADR-0002)
- **Why:** a server boundary is a security boundary. Each server has its own token audience, so a token stolen from the inventory server is useless against orders (D-12).
- **Cost:** four processes, four tokens per agent run, more deployment surface.
- **Rejected:** one "promoops-mcp" server. It is simpler, but any leaked token reaches every system.
- **Revisit when:** the number of servers makes token management the bottleneck.

**No MCP gateway** (ADR-0003)
- **Why:** a gateway that forwards the user's token is token passthrough, which the MCP spec forbids; one that exchanges tokens duplicates Keycloak.
- **Cost:** each server repeats the same validation code. Shared plumbing in `mcp_servers/common.py` keeps that to one implementation.
- **Revisit when:** a cross-cutting policy (rate limits, tenant routing) can only be enforced centrally.

**Stateless Streamable HTTP** (ADR-0002)
- **Why:** the tools are request/response, so no sticky sessions are needed, and replicas scale horizontally behind a plain Service.
- **Cost:** no server-initiated messages: no progress notifications and no elicitation.

**A deterministic quote workflow behind one tool, instead of letting the model add numbers** (spec 3)
- **Why:** the model picks tools and explains. `quoting__prepare_fulfillment_quote` recomputes every figure from tool evidence, in `Decimal`, and stores an evidence digest.
- **Cost:** the workflow is code that must change with the business rules; the model cannot improvise a new pricing case.
- **The point:** that is the intent. An improvised price is a liability.

**Scripted provider as the default** (ADR-0006)
- **Why:** demos, tests and CI run with no API key, no cost and deterministic output. Every record is labelled "simulated, no LLM".
- **Cost:** the default demo does not show real model behaviour. The paid `live_llm` test exists but has not been run.

## Security
**Exclusive audience on MCP servers, scope-bound audience instead of RFC 8707 resource indicators** (ADR-0004)
- **Why:** Keycloak puts audiences on scopes, not on resource parameters. Each MCP scope maps to exactly one audience, and each server requires `aud` to be exactly itself.
- **Cost:** one token per server per run, and a custom realm design to keep scopes and audiences one-to-one.

**Human approval bound to a digest; idempotent execution with an explicit "uncertain" state** (ADR-0005)
- **Why:** a legacy ERP can commit and then time out. Re-sending risks a duplicate order; not re-sending risks a lost one. The platform records `EXECUTION_UNCERTAIN`, never re-sends, and reconciles by client reference.
- **Cost:** a reconciliation job, more states, and a human for `NEEDS_ATTENTION`.
- **Revised in 7a (R7A-02):** a `NOT_SENT` execution may be retried under a new key, because nothing reached the ERP.

**Accepted risk: the agent may send its user's approved order** (R7S-05)
- **Why accepted:** the approval fixes the order, the amount and the recipient. An injection can only change *when* an approved order is sent.
- **Stricter option:** make sending a dashboard action by a human. It is one more click and one less autonomous step.

**Not done: least-privilege database roles** (L-2, R7S-02)
- **Honest status:** every service still uses the database owner's credentials. Approvals gate money, so a compromised pod could forge one.
- **The fix is known:** a migrator role, per-service grants, and optionally an HMAC on approval decisions. It was deferred phase after phase, and the reviews kept raising it. It is the first thing to do before any real deployment.

## Data and performance
**Indexes only where a plan justifies them** (7a, `docs/performance/DATABASE.md`)
- Three audit queries went from 16–20 ms to 0.9, 0.2 and 5.0 ms at 200k rows; queries already served by an index got nothing.
- **Cost:** every index slows writes on an append-heavy audit table. That is why speculative indexes were refused.

**Batching beats concurrency for the overview** (7a, R7A-05)
- Batching seven queries into a few cut p95 from 277 to 124 ms.
- Running the batched reads concurrently added nothing measurable, and it held five pooled connections per request. Sequential won.

**A cache that tells the truth about freshness** (spec 5)
- ERP reads go through Redis with single-flight loading, and the response keeps the upstream `retrieved_at`. A cached answer never pretends to be live.
- When Redis is down, reads go straight to the ERP (tested in `make test-failure`).

## Delivery
**Kind and Argo CD locally; AWS in Terraform validated but never applied**
- **Why:** the GitOps loop is fully demonstrated: a change and its revert, reconciled. That costs nothing and touches no real account.
- **Cost:** there is no evidence from a real cloud. EKS versions, IAM and networking are reviewed, not exercised.

**Simulators for every external system**
- **Why:** no real HIT or PromoStandards endpoint is ever contacted, tests are deterministic, and failure modes can be injected on demand (commit-then-hang, rate limits, XXE payloads).
- **Cost:** the simulators encode an interpretation of public specs, not the real systems' quirks.
