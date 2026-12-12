# Phase 5 review: background jobs, alerts, cache and the operations dashboard

Date: 2026-12-11.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It did not write this code.
- **What it ran:** the unit, contract and integration suites (668 passed), `ruff` and `mypy` (clean). It read the frontend and the Playwright specs but did not run Playwright.
- The main agent verified each finding against the code before fixing it.
- Before the review, the main agent inspected the running dashboard in a real browser (Claude's browser pane, 1440×900) and fixed what it found: D-24 (port clash), D-25 (blank assistant page), D-26 (probe latency), plus a raw timestamp in an alert and a misplaced panel.
- **Human review:** not performed.

**Overall verdict from the reviewer:** authorization is enforced server-side on every dashboard route (human tokens, one scope per page, scope-filtered alerts). Jobs never resolve alerts on a failed run. No secrets were added. The findings are about partial scans, time limits, Redis configuration and data reach.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R5-01 | Medium | Capped scans (orders 2,000, inventory 5,000, shipments 100) resolved alerts they never re-checked | Read | `sync_alerts(complete=...)`: a truncated scan upserts but resolves nothing and records `resolution_skipped`. The shipment scan counts a full page as truncated | `test_partial_scan_resolves_nothing`, `test_truncated_order_scan_skips_resolution` |
| R5-02 | Medium | Fixed 300 s lock TTL with no time limit: a long run could outlive its lock and overlap a second instance | Read | Per-job TTLs (300 s, reconciliation 900 s). JobRunner cuts the run 30 s before the TTL (`TIME_LIMIT_EXCEEDED`); Celery `time_limit` = TTL as a backstop | `test_run_is_cut_off_before_its_lock_expires` |
| R5-03 | Medium | Dashboard order reads are not limited by customer; the limitation text still promised Phase 4 | Read | **Documented, not fixed:** scoping needs the customer number on the ERP open-order list and an assignment model for support staff, a contract change outside Phase 5. KNOWN_LIMITATIONS corrected to state the current reach | — |
| R5-04 | Medium | The API holds the ERP account that can also submit POs, and the catalog key it never uses; dashboard upstream reads bypass `tool_invocations` | Read | Catalog key removed from the API (compose anchor split). Shared ERP account and audit gap **documented** (the simulator has one user) | Compose config |
| R5-05 | Medium | Redis `allkeys-lru` could evict broker or lock keys; clients had no socket timeouts | Read | `noeviction`; API cache client 0.3 s connect/read timeouts; worker lock client 2 s | `test_redis_failure_degrades_to_direct_load` (fast failure); configuration |
| R5-06 | Medium | Spec claimed a review document and a status before they existed; status docs were stale | Read | This document; PROJECT_STATUS, CHANGELOG, RTM updated with the verified results | — |
| R5-07 | Low-Med | Dashboard ERP reads had no overall deadline, and concurrent cache misses each scanned the ERP | Read | Every upstream read is bounded by `orders_tool_timeout_seconds` (503 `UPSTREAM_TIMEOUT`); single-flight per key in the cache | `test_slow_erp_is_a_bounded_503`, `test_concurrent_misses_share_one_load` |
| R5-08 | Low-Med | Sign-out removed the user before `signoutRedirect`, dropping `id_token_hint`; tokens were not revoked | Read (oidc-client-ts 3.5 source behaviour) | `signoutRedirect()` only, with `revokeTokensOnSignout: true` | Playwright "sign-out ends the SSO session" (Keycloak asks for credentials again) |
| R5-09 | Low-Med | Comment overstated crash recovery; beat had no expiry (backlog after an outage); crashed runs left RUNNING rows | Read | `task_reject_on_worker_lost`; beat entries expire after one interval; the next run closes stale RUNNING rows as `FAILED`/`ABANDONED` | `test_abandoned_running_rows_are_closed` |
| R5-10 | Low | Integrations, jobs and overview needed only a human token; job summaries leaked counts across scopes | Read | Shared panels need at least one business scope; each job's summary is hidden without its data scope | `test_shared_panels_need_a_business_scope[4]`, `test_job_summaries_are_hidden_without_their_scope` |
| R5-11 | Low | `//host` accepted as a post-login target; 401 had no sign-in action | Read | Target must match `^/(?![/\\])`; a 401 shows "Your session has expired" with a sign-in button | Checked with a regex table; UI by inspection |
| R5-12 | Low | ERP status text and explanations (including the seeded injection note) shown as plain timeline labels | Read | Timeline labels use PromoOps' own lifecycle; ERP text is quoted as "ERP note (unverified)"; carrier events are labelled as carrier-reported | By inspection |
| R5-13 | Low | Spec/code drift: low-stock wording, warehouse shipments UI, the mocked 503, untested "ERP down keeps alerts" | Read | Spec corrected (wording, where shipments live, the 503 injection noted) | `test_erp_down_keeps_existing_order_alerts_open` |
| R5-14 | Low | Reopened alerts kept the old `first_seen_at`; no composite indexes; no retention | Read | Reopening resets `first_seen_at`; indexes on (job_name, started_at) and (integration, checked_at) in migration 0008; retention documented as open | `test_reopened_alert_restarts_its_age`, the metadata parity test |
| R5-15 | Low | The KNOWN_LIMITATIONS edit swallowed the `## Testing` heading; `dashboard_origins` not validated | Read | Heading restored; origins must be exact `http(s)://host[:port]` | `test_dashboard_origins_must_be_exact[5]` |

## After the fixes
- The main agent re-inspected the dashboard in the browser and found one more defect: sign-in always returned to the overview (D-27). It was fixed and covered by Playwright, together with an E2E check that sign-out ends the SSO session (R5-08).

## Checked and found sound by the reviewer
- Human-only and per-scope enforcement on every dashboard route; alert visibility filtered by scope in lists and counts; approvals still require `orders:approve` and a human client; `audit:read` role-gated.
- Browser tokens carrying `orders:read`/`logistics:read` cannot be replayed to MCP servers (exclusive audience).
- Ownership: agent history and run reads by owner; `/me/customers` by subject.
- Input validation: every query and path parameter is patterned, bounded or an enum; the LIKE search is bound and escaped; cache keys come only from validated identifiers.
- CORS: exact origins, GET/POST, no credentials.
- Browser: no `dangerouslySetInnerHTML`, no data-driven `href`; PKCE S256; `state` from the library's store.
- Jobs: a failed run never reaches `sync_alerts`; upsert and resolve share one transaction; Lua compare-and-delete lock release; only upstream errors are retried.
- Cache: original `retrieved_at` kept; corrupt entries replaced; errors never cached; nothing user-specific cached.
- Frontend: money formatted from decimal strings without float arithmetic; business dates formatted in UTC; approve sends the digest of the payload shown; reject requires a reason.
