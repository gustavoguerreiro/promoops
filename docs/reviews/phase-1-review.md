# Phase 1 Review: Consolidated Findings

Date: 2026-12-10. Scope: everything in Phase 1 (inventory-mcp, API, security, data, tests, Docker/Compose/Keycloak).

## How the review was performed (honest account)

| Pass | Performed by | Independence |
|---|---|---|
| Mutation check on security tests | Main implementing agent | Not independent, but mechanical: it disabled PyJWT `aud` verification and observed which tests failed |
| Correctness / architecture / reliability / tests / deployment | **Separate subagent** (general-purpose), fresh context, read-only instructions | Did not write the code |
| Adversarial security | **Separate subagent** (general-purpose), fresh context, read-only, allowed local probes against 127.0.0.1 only | Did not write the code |
| Consolidation, verification, fixes | Main implementing agent | Each finding was re-checked against code or a reproduction before being accepted |
| **Human review** | **Not yet performed** | — |

The two reviewers ran in parallel. Correctness findings are prefixed `F-`; security findings `M-`/`L-`/`I-`.

## Self-found before external review

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| S-01 | High (assurance) | The SDK audience check was vacuous: the adapter reported the *configured* audience as `AccessToken.resource` (defect D-01) | Fixed: the resource now comes from the token. Regression tests: unit test + `test_sdk_audience_layer_holds_when_verifier_audience_check_is_disabled` |

## Consolidated findings

Duplicates merged: F-01 = L-1, F-08 = M-1, F-11(e2e) = L-6b, F-09 = I-4(404).

| ID | Sev. | Finding | Verified? | Resolution | Regression test |
|---|---|---|---|---|---|
| F-01 / L-1 | Medium | Audit fail-open only caught `SQLAlchemyError`. A refused connection raises `ConnectionRefusedError` (an `OSError`), which escaped `finally`, turned successful reads into errors, and masked error codes | **Reproduced** (script showed `ConnectionRefusedError` escaping) | **Fixed:** catch all exceptions in `record()`, plus a 2 s timeout | `test_audit_recorder_fails_open_on_connection_errors`, `test_audit_failure_does_not_change_tool_result` (both fail on the old code; mutation-checked) |
| M-1 / F-08 | Medium | Transport 401/403 and SDK schema rejections never reach the tool, so they are not in `tool_invocations`. The spec said "every invocation" | Confirmed by reading SDK middleware order | **Spec corrected.** These requests appear in the structured access log only. A durable `audit_events` table for rejections is **deferred to Phase 4** | Test asserts no row for SDK-rejected args (`test_invalid_arguments_rejected_before_tool_runs`) |
| F-02 / L-6a,c | Medium | Docs cited files that did not exist (`docs/reviews/…`, PROJECT_STATUS, `test_logging.py`, `test_migrations.py`) and claimed an untested property | Confirmed. Some files were written concurrently with the review | **Fixed:** files now exist, references corrected, the ADR-0004 claim reworded and now backed by a test | `test_sdk_audience_layer_holds_when_verifier_audience_check_is_disabled` |
| F-03 | Medium | API parameter `warehouse_codes` ≠ spec `warehouse_code` | Reproduced (422) | **Spec updated** to `warehouse_codes`: one name across MCP and REST | `test_repeated_warehouse_filter` |
| F-04 | Medium | The invalid-arguments test asserted only `is_error`, and did not prove "DB untouched"; duplicate warehouse codes reach the tool (the SDK ignores `uniqueItems`) | Confirmed | **Fixed:** the test asserts the SDK validation message and no audit row; a separate test covers the duplicate case → `INVALID_ARGUMENT` | `test_invalid_arguments_rejected_before_tool_runs`, `test_duplicate_warehouse_codes_rejected_by_tool_validation` |
| L-2 | Low | All services connect as the Postgres bootstrap superuser | Confirmed | **Open, deferred to Phase 4** (least-privilege app role + separate migrator role, together with T4 audit integrity). Recorded in KNOWN_LIMITATIONS | — |
| L-3 | Low | Redaction missed URL userinfo, quoted JSON secrets, Basic auth and list extras | Reproduced | **Fixed** | `test_redaction_gaps_from_security_review`, `test_list_extras_are_redacted` |
| L-4 | Low | No `typ` check: RS256 ID or refresh tokens with our `aud` would be accepted | Reproduced by the reviewer with minted tokens | **Fixed:** require `typ == "Bearer"`. Verified that real Keycloak access tokens pass (`make test-e2e`, `make demo`) | `test_non_access_token_types_rejected` |
| L-5 | Low | ADR-0004 claimed audience binding is a realm invariant; a client-level mapper breaks it | Confirmed (`promoops-no-scope-client`) | **ADR reworded:** the scope is the binding control | — |
| L-6b / F-11 | Low | E2E audit assertion `count >= 1` on a reused subject; weak API/AC1-03 assertions; missing tests | Confirmed | **Fixed:** E2E pins a unique correlation ID; whole-model API equality; freshness assertions; `UNKNOWN_WAREHOUSE`, TIMEOUT, and success-audit tests added | several |
| L-6d | Low | Host test accepted 400/403/421 | Confirmed (server returns 421) | **Fixed:** asserts 421 | `test_invalid_host_rejected` |
| F-05 | Low | Tool deadline didn't cover the audit write; pool checkout could wait 30 s | Confirmed in code | **Fixed:** audit timeout 2 s; `pool_timeout=5` | covered by audit tests |
| F-06 | Low | JWT leeway doesn't apply to `exp` on the MCP server (the SDK re-checks `expires_at` strictly) | Confirmed in SDK source | **Documented** (ADR-0004): strict expiry on MCP is acceptable | — |
| F-07 | Low | `INVALID_ARGUMENT` and `TIMEOUT` undocumented; API timeout returned generic 500 | Confirmed | **Fixed:** spec error tables updated; API returns 504 `TIMEOUT` | `test_timeout_maps_to_timeout_code` |
| F-09 | Low | Starlette routing 404 bypassed problem+json | Reproduced | **Fixed** | `test_routing_errors_are_problem_json` |
| F-10 | Low | Client mapped any unrecognised error to `INVALID_ARGUMENT` | Confirmed | **Fixed:** `UNKNOWN_ERROR` default | `test_client_error_parsing` |
| F-12 | Low | `httpx2` used directly but undeclared | Confirmed | **Fixed:** declared in `pyproject.toml` | — |
| F-13 | Info | Services didn't wait for Keycloak | Confirmed | **Fixed:** `depends_on: keycloak: service_healthy` | `make up` |
| F-14 | Info | Doc drift (`char(2)`, nullable `data_as_of`, "SDK validates inputSchema") | Confirmed | **Fixed** in specs | — |
| I-1 | Info | SDK validation errors echo `input_value`; unknown argument names are silently ignored | Confirmed | **Accepted and documented** in MCP_CONTRACTS. Identity and approval never come from arguments (SEC-02) | — |
| I-2 | Info | SDK `host:*` wildcard is a prefix match | Confirmed in SDK source | **Fixed:** defaults are exact host:port values (compose already used exact values) | — |
| I-3 | Info | Only `product_description` is labelled untrusted | Accepted | Phase 3: the agent's system prompt treats **all** tool output as data; labelling is advisory | — |
| I-4 | Info | `/docs` is unauthenticated and loads Swagger JS from a CDN without SRI | Accepted for local dev | **Open:** disable or self-host docs outside dev (Phase 6) | — |
| I-5 | Info | `/health/ready` runs a DB query unauthenticated, with no rate limit | Accepted | Rate limiting in Phase 5 | — |
| I-6 | Info | A client-chosen correlation ID can collide with another request's | Accepted | Documented. Correlation IDs are not security identifiers | — |
| I-7 | Info | `.env` file mode; no https enforcement on issuer URL; tag-pinned images; no resource limits | Partially fixed | `.env` is chmod 600 on POSIX; the rest is planned for Phase 6 | — |

## Rejected or unsupported findings

None were rejected outright. Two were adjusted after verification:
- **F-02:** partially stale at report time. `CHANGELOG.md` was being written in parallel. The finding was still valid for `docs/reviews/` and PROJECT_STATUS.
- **L-6a:** the reviewer correctly noted that in normal operation the SDK check is a regression guard rather than an extra runtime control. The ADR now says exactly that.

## Post-fix verification

See `docs/PROJECT_STATUS.md` → "Latest verified results".

## Remaining risks

- M-1: requests rejected at the transport or schema layer are not in the durable audit (Phase 4).
- L-2: services use the Postgres superuser role (Phase 4).
- Human review has not happened.
