# Feature 7a — Hardening: failure injection, performance, database, multi-reviewer, clean install

Status: **Locally verified, Independently reviewed** (2026-12-13; review `docs/reviews/phase-7a-review.md`). FR-7a-5 verified 2026-12-14: a fresh clone of `a537d5b` installed and passed every step with no manual action (PROJECT_STATUS). Phase 7, first slice. Scope: master prompt §33 Phase 7: "multi-reviewer assessment, security review, failure injection, performance tests, database optimization, reproducibility checks, clean installation validation". The documentation review, requirements traceability review, interview and demonstration preparation are 7b.

## 1. Functional requirements
| ID | Requirement |
|---|---|
| FR-7a-1 | **Failure injection** (`make test-failure`, marker `failure`, `tests/failure/`: real containers stopped and restarted; excluded from `make test-e2e` because it disrupts the stack). Each case asserts the documented behaviour and that the platform recovers after the dependency returns: <br>• **ERP down:** order routes answer 503 with a stable code; the integration check records DOWN and raises `INTEGRATION_DOWN`; inventory and catalog keep working. <br>• **Carrier down:** logistics-mcp stays up and its freight tool fails with a stable carrier code; the agent feasibility run completes, says nothing was quoted, and stores no quote, while the inventory and catalog steps still succeed. <br>• **Redis down:** dashboard reads still work (cache bypass). <br>• **Identity provider down:** a token already issued is still accepted (cached JWKS); a new login fails. <br>• **Application database down:** readiness 503, liveness 200; ready again after restart |
| FR-7a-2 | **Performance** (`make perf`): a closed-loop load generator (httpx, N concurrent clients, fixed duration) against the running stack. It reports throughput and p50/p95/p99 per scenario: <br>• `check_stock_availability` through MCP (NFR-07: p95 < 200 ms); <br>• the inventory availability API; <br>• the dashboard overview; <br>• the audit list. <br>Results go to `docs/performance/RESULTS.md` with the machine, the commit and the exact command. Nothing is extrapolated |
| FR-7a-3 | **Database optimization:** generate an append-only volume representative of months of use (synthetic: 200k tool invocations, 50k job runs, 25k integration checks, 5k alerts) in a separate scratch database. `EXPLAIN (ANALYZE, BUFFERS)` the dashboard and audit queries. Add the indexes the plans justify (migration 0009), and record the before/after plans and timings in `docs/performance/DATABASE.md`. Query shapes that issue one round trip per item (per job, per integration) are batched where the plan shows it pays |
| FR-7a-4 | **Multi-reviewer assessment:** two independent reviewer subagents with different briefs. One reviews security across the whole repository (authN/authZ boundaries, injection, secrets, supply chain); the other reviews architecture and correctness (domain boundaries, idempotency, concurrency, error handling). Findings are fixed or documented in `docs/reviews/phase-7a-review.md` |
| FR-7a-5 | **Clean installation and reproducibility:** a fresh `git clone` of the committed repository into a new directory. Then `make bootstrap` (new secrets), `make up`, `make seed`, `make demo`, `make test`, `make test-e2e` and `make test-web`, run from that clone with the original stack stopped. Every step's result is recorded; a step that needs anything not in the repository is a defect |

## 2. Acceptance criteria
| ID | Criterion |
|---|---|
| AC7a-01 | Every failure-injection test passes, and the stack is healthy after the suite |
| AC7a-02 | NFR-07 is measured: the result is recorded, pass or fail, with the evidence |
| AC7a-03 | Each new index is justified by a plan that changed; none is added speculatively |
| AC7a-04 | The fresh clone installs and passes the full verification without manual steps |
| AC7a-05 | Changed queries keep their API contracts: the dashboard integration tests pass unchanged |
