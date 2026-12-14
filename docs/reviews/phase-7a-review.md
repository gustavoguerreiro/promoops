# Phase 7a review: whole-repository assessment by two independent reviewers

Date: 2026-12-13.

**How the review ran (FR-7a-4):**
- Two **separate reviewer subagents**, each starting from a fresh context with read-only instructions, different briefs and a 20-minute time box. They ran in parallel and did not see each other's results.
  - **Security:** authentication and authorization end to end, injection, money and state integrity, secrets, supply chain and deployment. Ran the unit suite (436 passed).
  - **Architecture and correctness:** layering rules, idempotency, concurrency and failure, error handling, data model and migrations, test quality, documentation claims. Ran the unit suite, `ruff check`, `ruff format --check` and `mypy`.
- Both covered the whole repository, including the uncommitted 7a work, and were told not to repeat findings that earlier phase reviews had fixed.
- Every finding was checked against the code before it was accepted. **Human review:** not performed.

## Security findings
| ID | Sev. | Finding | Resolution |
|---|---|---|---|
| R7S-01 | **High** | The release workflow (`workflow_run` after CI, `branches: [main]`) would also run for a **fork's** pull request from a branch named `main`. It would then build and push the fork's images, and run the fork's Python with a write token to open a promotion PR | Both jobs now require a `push` event, branch `main` and this repository as the head repository. The promotion job checks out `main` and verifies the released commit is on it before running any script. Test: `tests/unit/test_release_workflow.py`; `make ci-lint` clean |
| R7S-02 | Medium | Every service connects as the database owner. Since Phase 4 that gates money: code execution in any pod could drop the self-approval CHECK and write an approved, self-consistent row. The threat model overstated T4 and E2 | **Documented, not fixed** (L-2): the threat model now marks T4 and E2 as open against a compromised pod, and KNOWN_LIMITATIONS gives the fix (migrator role, per-service grants, optionally an HMAC on approval decisions) |
| R7S-03 | Low/Med | The API had no body limit, and FastAPI parses a JSON body before the auth dependency runs, so an unauthenticated client could make it buffer huge bodies | `BodyLimitMiddleware` (64 KiB, declared and chunked bodies, `413 PAYLOAD_TOO_LARGE` before routing); staging ingress sets `proxy-body-size` explicitly. Test: `test_oversized_bodies_are_refused_before_authentication`. Threat model D1, API contract and limitations updated |
| R7S-04 | Low | Agent-run caps are per process, so they multiply with API replicas, and there is no time-window rate limit | Documented (KNOWN_LIMITATIONS, threat model D1); fix proposed: a Redis token bucket per user |
| R7S-05 | Low | An injection read in a later run could make the agent send its user's *approved* order earlier than intended | Accepted risk, documented (threat model A1, KNOWN_LIMITATIONS). The order, amount and recipient cannot change; a stricter design makes sending a human action |
| R7S-06 | Low | Base images in Dockerfiles were pinned by tag, so a re-tagged upstream image could flow into a release | Every `FROM` and `COPY --from` image is pinned by digest. Test: `tests/unit/test_dockerfile_pins.py`. Threat model K4 updated |
| R7S-07 | Low | Token-endpoint and JWKS clients honoured proxy environment variables, unlike the upstream adapters | `trust_env=False` on every service HTTP client. Test: `tests/unit/test_http_client_hygiene.py` (the demo CLI is exempt) |

## Architecture and correctness findings
| ID | Sev. | Finding | Resolution |
|---|---|---|---|
| R7A-01 | Medium | `ruff format --check` failed on one committed test file, so CI's lint step would fail | Reformatted; `make lint` clean |
| R7A-02 | Medium | A `NOT_SENT` execution could be retried only with its original key, which nothing returns; a later agent run with a new key got `EXECUTION_EXISTS` forever | The requester may retry a `NOT_SENT` execution under a new key (nothing reached the ERP, and the ERP dedupes on the client reference); keys used elsewhere are still refused. Test: `test_not_sent_can_be_retried_under_a_new_key_by_its_requester`. Spec 4c and ADR-0005 updated |
| R7A-03 | Low | Spec 4c still said `UNIQUE(idempotency_key)`; the model is `UNIQUE(requester, idempotency_key)` | Spec aligned |
| R7A-04 | Medium | The new batched overview and integrations SQL had no value-level tests | `tests/integration/test_dashboard_queries.py`: success filter and newest-run selection per job; one entry per integration, newest-first history, latest status |
| R7A-05 | Low | The concurrent overview held up to five pooled connections per request and could starve approvals | Reads run sequentially again. Measured: the overview p95 is unchanged (124.5 → 125.7 ms), because batching was the gain |
| R7A-06 | Low | "Low stock only" filtered after the row limit and could drop low-stock rows | The predicate moved into SQL, before `LIMIT`. Test: `test_low_stock_filter_applies_before_the_row_limit` |
| R7A-07 | Low | A cancelled or killed agent run stayed `running` forever | Cancellation records the run as `failed/CANCELLED` (shielded) and re-raises; each new run closes runs older than one hour as `failed/ABANDONED`; the run time limit is bounded below that. Tests in the orchestrator and persistence suites |
| R7A-08 | Low | Weak failure-injection assertions: a vacuous check on an empty quote list, a possible cached 200, JWKS not warmed, and a whole-module skip that let `make test-failure` pass with 0 tests | Exact assertions on the run's steps and answer; the order cache is flushed; one authenticated call before stopping Keycloak; a missing stack fails under `make test-failure`. **The stronger assertion found a spec imprecision:** with the carrier down, logistics-mcp stays up, so `unavailable_servers` is empty and the freight step fails with `CARRIER_TIMEOUT`. Spec FR-7a-1 now says exactly that |
| R7A-09 | Low | Documentation claims the code no longer supported: tool and migration counts, "planned" sections that are built, MinIO instead of SeaweedFS, ADR-0005 still "Proposed", "durable audit of every tool call" | All corrected (PROJECT_STATUS, ARCHITECTURE, ADR-0005, README) |
| R7A-10 | Low | The quoting domain imported `ToolOutcome` from the agent package | Moved to `promoops.tool_outcome`, re-exported by the agent package |

## Verification after the fixes
- `make lint`, `make typecheck`: clean. `make test`: **728 passed**. `make test-e2e`: 56 passed, 15 skipped (observability profile not running). `make test-web`: 10 passed.
- `make test-failure`: 5 passed in each of the last three consecutive runs. One earlier run after the fixes failed and its output was not kept, so the cause is unknown; it did not reproduce in the three runs that followed.
- `make perf`: run 3 in `docs/performance/RESULTS.md`, 0 errors, NFR-07 met.
