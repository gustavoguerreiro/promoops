# Real Defects Found During Development

Every entry below actually happened in this repository, with the evidence named. This is **study material** for Gustavo, so he can understand and explain the system. It is not a script for the job application's "tell us about an integration that failed" question; that answer must describe his own experience.

## D-01: The SDK's audience check was silently vacuous (security, Phase 1)
- **What failed:** ADR-0004 claimed two independent audience checks: PyJWT `aud` verification, plus the MCP SDK's `validate_token_resource`. A mutation test disabled the PyJWT check, and wrong-audience tokens were accepted. The SDK compares `AccessToken.resource` with its configured resource URI, and our adapter filled `resource` from *configuration*, so the second check could never fail.
- **Fix:** the adapter now reports the token's own `aud` value. With PyJWT's audience check disabled again, the contract tests still reject wrong-audience tokens. Regression test: `test_adapter_reports_token_audience_not_configured_audience`.
- **Lesson:** a defence-in-depth claim needs a test that disables one layer and shows the other still holds.

## D-02: Keycloak rejects an empty `scope` parameter (integration, Phase 1)
- **What failed:** the first `make demo` run crashed at step 7. The client-credentials request for the no-scope client sent `scope=` (empty), and Keycloak answered HTTP 400.
- **Fix:** omit the parameter when no scope is requested (`fetch_client_credentials_token`). The E2E test `test_audience_ok_but_scope_missing_is_403` covers this path.
- **Lesson:** an OAuth server's handling of empty versus absent parameters differs between implementations. Test against the real IdP, not only against minted tokens.

## D-03: An unquoted forward reference in an ORM model (correctness, Phase 1)
- **What failed:** `Mapped[list[ProductVariant]]` on `Product` referenced a class defined later in the module. Without `from __future__ import annotations` this raises `NameError` at import time. Ruff (F821) caught it before any test ran.
- **Fix:** quote the annotation: `Mapped[list["ProductVariant"]]`.

## D-04: Spec drift: one status covering two different situations (design, Phase 1)
- **What failed:** the first contract overloaded `REQUIRES_SAFETY_STOCK` to also mean "enough stock, but only split, and split was disallowed". While implementing, it became clear that a caller could not tell which human decision was needed.
- **Fix:** added `REQUIRES_SPLIT_SHIPMENT`, updating the spec and the code in the same change.

## D-05: Audit "fail-open" failed closed on a real outage (reliability, found by the independent reviewers)
- **What failed:** the audit recorder caught only `SQLAlchemyError`. When the database refuses connections, asyncpg raises a plain `ConnectionRefusedError`. That escaped the tool's `finally` block, turned successful reads into errors, and replaced `INTERNAL_ERROR` with an unrecognised message, which the client then labelled as the caller's fault (`INVALID_ARGUMENT`).
- **Fix:** catch every exception in the fail-open path, bound it with a 2 s timeout, and make the client default to `UNKNOWN_ERROR`. Two regression tests fail on the old code (mutation-checked).
- **Lesson:** "fail open" must be tested with the exception types the driver really raises, not the ones the ORM documents.

## D-06: Any RS256 token with the right audience was accepted (security, found by the independent reviewer)
- **What failed:** the verifier did not check the token type. An ID token or refresh token signed by the same key with a matching `aud` would have passed.
- **Fix:** require `typ == "Bearer"`, the claim Keycloak puts on access tokens. Verified against real Keycloak tokens with `make test-e2e`. Regression test: `test_non_access_token_types_rejected`.

## D-07: A spec said "every invocation is audited", but the architecture made that impossible (design, found by both reviewers)
- **What failed:** the SDK rejects missing scopes (403) and invalid arguments before the tool body runs, and the audit lived in the tool body.
- **Fix:** the spec now states exactly what is audited. Durable auditing of rejections is planned for Phase 4. A test asserts the current behaviour, so a change is visible.
