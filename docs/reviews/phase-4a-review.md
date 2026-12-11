# Phase 4a review: human identities, role-gated scopes, user-delegated agent runs

Date: 2026-12-11.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It did not write this code and was told never to call the paid Anthropic API.
- **What it ran:**
  - the 4a unit tests (12 passed) and the E2E suite (40 passed);
  - live Keycloak probes: exchange variants, lifetime and login clients;
  - read-only admin API reads;
  - leak checks on logs, the DB and container environments.
- The main agent verified each finding before fixing it. **Human review:** not performed.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R4a-01 | **Medium** | The spec premise "an exchanged token keeps the subject token's expiry" was **false**. Keycloak 26.4 issues a fresh 5-minute token, bounded by the user's SSO session. A delegated token outlived the user's token and was still accepted by inventory-mcp, and the API's 150 s rule rested on the wrong reason | **Reproduced** by the reviewer (live) | Spec 4a, ADR-0004 and KNOWN_LIMITATIONS corrected. The API now requires only 30 s of subject validity (the exchange happens at connect) and sends a Bearer challenge. The real behaviour is pinned by E2E. The lifetime guard in `ExchangeTokenSource` remains, to catch a realm lifespan change | E2E `test_exchanged_tokens_get_a_fresh_lifespan`; unit `test_run_rejections`, `test_expiring_token_gets_a_bearer_challenge` |
| R4a-02 | Low | Chained re-exchange: the holder of the agent secret can re-exchange delegated tokens until the user's session ends (still limited by the user's roles) | Reproduced | Accepted and documented as a residual risk (spec 4a §9, threat model E1). The secret is only in the API container. A Keycloak exchange policy is listed for Phase 6 | — |
| R4a-03 | Low | A whitespace-only question returned 500 with a traceback | Reproduced (live) | The request model strips whitespace before the length check, so it now returns 422 | `test_missing_token_and_bad_body` |
| R4a-04 | Low | Duck-typed `exc.reason` could put free text from any library into the prompt and the DB | Read | Only our own exception types supply a reason code; anything else is reported by type name | `test_unavailable_reasons_are_codes_never_free_text` |
| R4a-05 | Low | Test-only password-grant client, a shared password and no brute-force protection | Read (admin GET) | `bruteForceProtected: true` (10 failures). A realm test guards that exactly one direct-grant client exists, that it is labelled TEST ONLY, and that only `promoops-agent` can exchange. Stripping the client from deployment realms is Phase 6 (documented) | `test_role_gating_matches_spec_4a` |
| R4a-06 | Low | One user could hold every global slot | Read | Per-user cap of 2 below the global cap of 4 | `test_one_user_cannot_hold_every_slot`, `test_concurrency_limit` |
| R4a-07 | Low | GET always returned `quotes: []` | Read | The reader loads the run's quotes | `test_get_returns_the_runs_quotes` |
| R4a-08 | Info | Login clients also offer `inventory:read`, which the spec did not list | Live | Documented in FR-4a-4 (role-gated; inventory-mcp rejects the two-audience token) | — |
| R4a-09 | Info | Test gaps: exchange refusal cases, a lenient auditor assertion, a stale comment | Read | Added E2E refusals for `audience` retargeting, `requested_subject`, service-account and garbage subjects. The auditor assertion is now exactly 401 (no API audience). Comment fixed. API route tests are in-process ASGI unit tests (spec §11 updated) | `test_exchange_refuses_*` |
| R4a-10 | Info | Doc drift (status, PROJECT_STATUS); no challenge header on `TOKEN_EXPIRES_TOO_SOON` | Read | Fixed | As R4a-01 |

## Checked and found sound by the reviewer
- **Role gating:** correct for login and exchange, for every user and for service accounts.
- **The agent's limits:** it cannot obtain `agent:run`, the API audience or another client's `azp`. `HUMAN_CLIENTS` cannot be spoofed.
- **Identity and ownership:** identity comes only from the token. Ownership is in the SQL `WHERE` clause, and another user's run returns the same 404 as a missing one.
- **Tokens:** the subject token goes only to the token endpoint. No tokens appear in logs or the DB, and the agent secret is only in the API container.
- **Concurrency:** the limit is race-free and slots are released on errors.
- **Keycloak down:** servers are reported unavailable and the run stays bounded.
- **Allowed hosts:** the compose allow-lists add exact service names only; Origin lists are unchanged.

## Post-fix verification (2026-12-11)
- `make lint` and `make typecheck`: clean.
- `make test`: **565 passed**.
- `make up` (Keycloak recreated from the realm file): all services healthy.
- `make test-e2e`: **45 passed**.
- `make demo`: complete.
