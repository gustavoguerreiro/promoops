# Demo scenarios

Each scenario is one claim the platform makes, the evidence that shows it, and the automated test that keeps it true. Use them to pick what to show, or to answer "how do you know?".

| # | Claim | Show | Automated test |
|---|---|---|---|
| S1 | The agent answers a real operations question end to end, with numbers computed by code | Dashboard Assistant, or `make agent` / `make demo` step 24 | `tests/e2e/test_agent_e2e.py`, `web/e2e/dashboard.spec.ts` |
| S2 | A draft is not an order: a human approves a digest-bound payload, and nobody approves their own request | Draft as `rita.rep`, approve as `otto.ops`; the lock for `olivia.ops` | `tests/e2e/test_approvals_e2e.py`, Playwright "separation-of-duties lock" |
| S3 | Execution is idempotent, and an unknown outcome is reconciled, not retried blindly | `make reconcile`; spec 4c | `tests/e2e/test_execution_e2e.py` |
| S4 | Each token works on exactly one MCP server, with one scope per tool | `make demo` steps 6, 7 and 14 | `tests/e2e/test_keycloak_e2e.py`, `tests/unit/test_inventory_tool_authz.py` |
| S5 | The agent acts with the user's roles, never more (RFC 8693 token exchange) | A warehouse operator's run cannot read orders | `tests/e2e/test_delegation_e2e.py` |
| S6 | Prompt injection in tool data cannot trigger actions | `make demo` steps 17 and 25 | agent unit tests, `tests/e2e/test_agent_e2e.py` |
| S7 | Inputs are bounded and typed: no SQL, URL or path arguments | `make demo` steps 4, 5 and 23 | contract tests in `tests/contract/` |
| S8 | Legacy and third-party failures surface as stable codes, and the platform degrades instead of failing | `make demo` steps 13 and 18; `make test-failure` | `tests/failure/test_failure_injection.py` |
| S9 | Operations are watched: jobs raise and resolve alerts, integrations are checked | Overview and Integrations pages after `make jobs` | `tests/integration/test_monitoring_jobs.py` |
| S10 | Every tool call that reaches a tool is audited and traceable across services (refused requests are only logged, M-1) | Audit page; one Jaeger trace per run (`make obs-up`) | `tests/e2e/test_observability_e2e.py` |
| S11 | The same platform runs on Kubernetes, reconciled from Git | `make k8s-up`, `make k8s-smoke`, `make k8s-gitops-demo` | `tests/k8s/test_smoke.py` |
| S12 | Latency targets are measured, not assumed | `make perf`; `docs/performance/RESULTS.md` | NFR-07 recorded per run |

## Failure scenarios worth narrating
- **ERP down:** order pages show `ERP_UNAVAILABLE`, while inventory and catalog keep working. Within a minute the integration check raises `INTEGRATION_DOWN`, and it resolves itself on recovery.
- **Carrier down:** the agent still answers stock and pricing, says freight is unavailable, and stores **no** quote. A partial answer is never presented as a complete one.
- **Keycloak down:** tokens already issued keep working (cached signing keys); new sign-ins fail.
- **Postgres down:** readiness turns 503 so traffic stops, while liveness stays 200 so the orchestrator does not restart-loop the pods.
