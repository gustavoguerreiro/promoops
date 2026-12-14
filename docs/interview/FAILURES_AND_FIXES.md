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

## D-08: zeep's async client silently used a synchronous proxy (integration, Phase 2a)
- **What failed:** `AsyncClient.create_service()` is inherited from the sync client and returns a sync `ServiceProxy`. Calls returned an un-awaited coroutine, and zeep then crashed with `'coroutine' object has no attribute 'status_code'`. 13 of the 18 adapter tests failed at once.
- **Fix:** build `AsyncServiceProxy(client, binding, address=…)` explicitly (`src/promoops/integrations/legacy_erp.py`). The adapter integration tests cover it.

## D-09: "Works on my machine": zeep async needed an undeclared extra (packaging, Phase 2a)
- **What failed:** all tests passed locally, but the orders-mcp container exited at startup with "install zeep with the async extras". zeep's `AsyncTransport` requires `packaging`. The dev environment had it only because pytest depends on it.
- **Fix:** declare `zeep[async]`. **Lesson:** a production-only dependency set must be exercised. The container build plus `make up --wait` and the E2E suite caught what the unit tests could not.

## D-10: zeep's defaults are unsafe for untrusted XML, and its errors leak payloads (security, Phase 2a)
- **What failed (found by reading the source before use):** `Settings()` defaults to `forbid_dtd=False` and `forbid_external=False`, and zeep's `TransportError` embeds the raw response body in its message.
- **Fix:** explicit hardened `Settings`. The adapter never forwards or logs exception text, only stable codes. Test: an ERP response containing an XXE payload maps to `ERP_BAD_RESPONSE`, and the message contains no file content.

## D-11: Timezones missing on Windows (portability, Phase 2a)
- **What failed:** `ZoneInfo("America/New_York")` raised `ZoneInfoNotFoundError` on Windows, which has no system tz database.
- **Fix:** depend on `tzdata` in both the application and the simulator.

## D-32: The overview page waited on seven queries in a row (performance, found by the first load test, Phase 7a)
- **What failed:** under 8 concurrent clients, `GET /api/v1/overview` had a p95 of 277 ms and 43 req/s, against 91 ms for the inventory API on the same stack. The route awaited the alert counts, then the latest run of each job, then one query per integration, one after the other.
- **Fix:** one `LATERAL` query for the latest run of every job, one loose index scan for the integrations, and the overview's reads batched and run sequentially (first with `asyncio.gather`, reverted by R7A-05 because it held five connections). Measured again: p95 124 ms, 93 req/s (`docs/performance/RESULTS.md`).
- **A first attempt measured worse and was discarded:** a window function over the last 7 days of integration checks took 25.9 ms on the synthetic volume, against 5.1 ms before. Checks run every minute, so the window still held tens of thousands of rows (`docs/performance/DATABASE.md`).
- **Lesson:** measure before and after, on realistic volume. The plan of the "obvious" rewrite was five times slower than the code it replaced.

## D-31: An allow rule with no "from" (security, found by the independent reviewer, Phase 6b)
- **What failed:** to let the developer's browser reach the published services, each NetworkPolicy had a second ingress rule listing only a port. A rule without `from` admits every source, so any pod in any namespace could reach the MCP servers, Keycloak and the object store. The smoke test passed: it only checked that pods inside the release could not get *out*.
- **Fix:**
  - the MCP servers are no longer published;
  - published Services keep client addresses (`externalTrafficPolicy: Local`), and the rule admits only addresses outside the pod network;
  - a new smoke test proves the denial from a pod in another namespace, with a positive control.
- **Lesson:** test the direction you are protecting. An egress test cannot catch an ingress hole, and a policy is only as tight as its widest rule.

## D-30: Waves that waited on themselves (correctness, found deploying through Argo CD, Phase 6b)
- **What failed:** the databases had sync wave -1, but their ServiceAccounts (and the ConfigMaps) defaulted to wave 0. Argo CD applied wave -1, waited for it to be healthy, and the pods could not be created without their ServiceAccount.
- **Fix:** every resource of a component carries the component's wave; configuration and NetworkPolicies come first (-2).
- **Lesson:** an ordering annotation on one object is a promise about all its dependencies.

## D-29: A migration hook and an init container waiting for each other (correctness, found on the first Kind deploy, Phase 6b)
- **What failed:** the migration ran as a Helm post-install hook, and every application pod waited for the migrated schema in an init container. With `helm --wait`, Helm runs post-install hooks only after the pods are Ready, so each side waited for the other until the timeout.
- **Fix:** with an in-cluster database the migration is a regular Job, applied after the database and named by a hash of its pod template. With an external database it stays a pre-install/PreSync hook, which can run first.
- **Lesson:** "wait for X" plus "X waits for me" is a deadlock even across tools. Draw who waits for whom before choosing hooks.

## D-28: A label name that Prometheus already owned (observability, found by the independent reviewer, Phase 6a)
- **What failed:** the job metrics used a label called `job`. Prometheus reserves `job` for the scrape target, so it silently renamed ours to `exported_job`. The dashboard's per-job panels collapsed into one series, and a runbook query for the reconciliation job always returned nothing, which would tell an operator that reconciliation never ran.
- **Fix:** the label is `job_name`. A unit test forbids `job` on any family, and the E2E now evaluates every dashboard expression and checks the per-job split.
- **Lesson:** "the metric has data" is not "the panel is right". Test the queries people will read, not just the series behind them.

## D-27: Two navigations, one of them a transition (correctness, found by re-checking in the browser after the review, Phase 5)
- **What failed:** after sign-in the dashboard always opened the overview, never the page the user started from. A log line showed the right target and the navigation call. But React Router v7 runs navigations as transitions, while the "signed in" state update is urgent: the app rendered first, still at `/callback`, whose route redirected to `/` and won.
- **Fix:** the callback route renders nothing and the auth provider's navigation completes. A Playwright test covers it, and putting the redirect back makes that test fail.
- **Lesson:** two navigations in one tick are a race even in single-threaded code, once a framework schedules them at different priorities. Log first, then fix the cause, not the symptom.

## D-26: A health check that measured itself (observability, found during browser inspection, Phase 5)
- **What failed:** the dashboard showed all five integrations DEGRADED at the same moment, each at about 2.4 s. The probes ran concurrently on one event loop, so any synchronous stretch in one client (zeep parsing its WSDL on first use, for example) was counted as latency for every probe.
- **Fix:** the probes run sequentially with a 5 s timeout each, so each latency belongs to one system.
- **Lesson:** a measurement taken concurrently with other work measures the work too. Identical numbers across unrelated systems are a symptom, not a coincidence.

## D-25: The same React effect, a newer browser (correctness, found during browser inspection, Phase 5)
- **What failed:** the assistant page rendered blank. `useEffect(() => el?.scrollIntoView(...))` returned the call's result, and in current Chromium `scrollIntoView` returns a Promise. React took it for a cleanup function and threw on unmount.
- **Fix:** braces around the effect body; an error boundary now keeps a page failure inside that page with a retry, instead of blanking the app.
- **Lesson:** arrow-function shorthand in effects returns whatever the call returns, and platform APIs change their return types. Type checks passed; only running the page in a real browser found it.

## D-24: A fixed port that another project already owned (environment, found during browser inspection, Phase 5)
- **What failed:** Vite's default port 5173 was taken on 127.0.0.1 by another local project, while the dashboard bound `::1`. "localhost:5173" reached either app depending on address resolution, and CORS and the Keycloak redirect URIs depend on the exact origin.
- **Fix:** the dashboard uses port 5180 with `strictPort`, and the API's allowed origin is set explicitly in compose, so a rebuilt default cannot drift from it.
- **Lesson:** an origin is part of a security configuration (CORS, OAuth redirects). Pin it, and fail loudly when it is unavailable.

## D-23: An optimistic lock that guarded the wrong thing (correctness, found by the independent reviewer, Phase 4c)
- **What failed:** the reconciler read an uncertain execution, asked the ERP, and wrote its conclusion only "if the status is still what I read". Meanwhile another run had set NOT_SENT, the user had retried, and the retry was again UNCERTAIN, so the status matched. The stale "not found" then overwrote a retry that had actually created the order (ABA).
- **Fix:** guard on everything that changes between reads (status, attempt number, timestamp) and drop stale conclusions. The execution's own write is guarded on its attempt, and a discarded outcome is logged.
- **Lesson:** an optimistic check is only as good as the version it compares. A status value can repeat; a version cannot.

## D-22: Verifying the document but trusting the index (security, found by the independent reviewer, Phase 4b)
- **What failed:** drafting replayed each quote's stored evidence to prove the stored quote document was genuine. Then it read the expiry and the currency from the row's *columns*, which nothing verified. Extending one column revived an expired quote all the way to approval.
- **Fix:**
  - every value now comes from the verified document, and the indexed columns must agree with it;
  - the approval's quote expiry comes from content the digest binds;
  - approval payloads are re-hashed and recomputed from their draft before any decision.
- **Lesson:** after verifying something, use *only* the verified object. Any value read from beside it re-opens the hole the verification closed.

## D-21: A spike that proved the wrong thing about token lifetimes (security design, found by the independent reviewer, Phase 4a)
- **What failed:** the token-exchange spike compared the expiry of a freshly issued user token with the token exchanged from it in the same second. Both expiries matched, and I concluded "exchanged tokens keep the subject token's expiry". I built a rule on it (subject tokens need 150 s left) and documented it as a security property.
- **What is true:** Keycloak 26.4 issues exchanged tokens with a fresh 5-minute lifespan, bounded by the user's session. The reviewer showed a delegated token still accepted after the user's token had expired.
- **Fix:** spec, ADR and limitations corrected; the API rule reduced to what is actually needed (30 s for the exchange at connect); an E2E test now pins the real behaviour, and the residual risk is documented.
- **Lesson:** a spike must vary the variable it claims to measure. Here, that meant exchanging an *old* token. Encode spike conclusions as tests, so a wrong one fails loudly.

## D-19: A budget that stopped the conversation but not the side effect (security/correctness, found by the independent reviewer, Phase 3)
- **What failed:** budgets were checked before each *model* turn. A turn that used the last allowed turn, or pushed spend over the limit, could still request tools. Those tools ran, including the quote workflow, which persists a quote. The run then reported `budget_exceeded` and told the user not to rely on any figure, while a valid quote ID sat in the database.
- **Fix:** the budget is checked again after the turn and before any of its tools run. Tests now assert that nothing executed and nothing was stored.
- **Lesson:** a limit must sit in front of the *effect*, not in front of the next request. Test the side effects of a stopped run, not just its status.

## D-20: Two calendars that disagreed about Christmas (correctness, found by the independent reviewer, Phase 3)
- **What failed:** logistics-mcp got its holidays from a compose variable, and the agent's own setting defaulted to none. For 11 business days from 2026-12-10, the agent set the deadline on 12-25. After the first fix, the new E2E test found a second default (an orchestrator built without a calendar) with the same bug.
- **Fix:** one holiday list in code is the default everywhere, with one override variable for both. A parity test covers it, and an E2E test checks it against the running stack.
- **Lesson:** "configure it the same in two places" is a bug waiting to happen. Give shared business rules one source, and test the defaults, not only the configured path.

## D-17: The S3 identities could be bypassed through the store's own filer (security, found by the independent reviewer, Phase 2d)
- **What failed:** least privilege was enforced at the S3 gateway, and the tests proved it there. But `weed server` also starts a master, volume server and filer that accept unauthenticated HTTP. They listened on the compose network, so the catalog simulator container could read and overwrite assets directly.
- **Fix:** bind the internals to loopback and expose only the S3 gateway; isolate the store on its own network. The E2E suite now probes 8888, 9333 and 8080 from the one application container that shares the network, with a positive control on 8333.
- **Lesson:** a permission model is only as strong as the *other* listeners of the same process. Test the network surface, not just the API you configured.

## D-18: Hardening that broke startup, and the better fix (Phase 2d)
- **What failed:** adding `cap_drop: ALL` to a container running as root made it unable to write its uid-1000 data directory (root without `DAC_OVERRIDE` is just another user).
- **Fix:** run as the owning user (`user: 1000:1000`) instead of restoring capabilities. This is non-root, all capabilities dropped and read-only, and the fresh-install check caught it before commit.

## D-15: Claiming a review before it existed (process, found by the independent reviewer, Phase 2c)
- **What failed:** to save time, the docs were updated in parallel with the 2c review. The README and the traceability matrix said "independently reviewed" while the reviewer was still running, which is exactly what the project's honesty rules forbid. The reviewer caught it as R2c-03.
- **Fix:** status claims are written only *after* the evidence file exists. The 2c review record, fixes and verification now back the claim.
- **Lesson:** "done" language is a claim about evidence. Write it last.

## D-16: A rounding test that could not detect wrong rounding (test quality, Phase 2c)
- **What failed:** the "half-up" test used 1.0005 × 101 = 101.0505, which is not a tie, so every rounding mode except UP gives the same answer. The reviewer's mutation run showed HALF_EVEN and DOWN both passing.
- **Fix:** exact ties (2.025 → 2.03; 5.12505 → 5.1251) with literal expected values; both mutants now fail.
- **Lesson:** a money test must include an input where the alternatives disagree.

## D-13: A 65 KB gzip body walked past a 256 KB size cap (security, found by the independent reviewer, Phase 2b)
- **What failed:** both adapters capped responses while reading `aiter_bytes()`, which yields **decompressed** chunks. httpx advertises `gzip, deflate` by default, so a hostile upstream could send a tiny compressed body that inflated to tens of megabytes in one synchronous call, before any check ran.
- **Fix:** request `Accept-Encoding: identity`, refuse any other `Content-Encoding`, and count raw bytes (`aiter_raw()`). A related trap: `aiter_raw()` raises on responses that are already buffered in memory, which in-process test transports produce, so that case is handled explicitly.
- **Lesson:** a size limit has to be enforced on the representation actually held in memory, and compression changes what that is.

## D-14: The "fix" for the simulator body cap returned 400, not 413 (Phase 2b)
- **What failed:** raising an exception from a wrapped ASGI `receive` to abort oversized uploads looked right, but FastAPI catches every exception while parsing a body and answers 400.
- **Fix:** read the body up to the cap *before* invoking the app, then replay it. The regression test asserted the exact status code, which is why the mistake surfaced immediately.

## D-12: One Keycloak token could unlock two MCP servers (security, found by the independent reviewer, Phase 2a)
- **What failed:** audience mappers live on scopes. A client requesting `inventory:read orders:read` got a token with **both** audiences, and each server accepted it because "aud contains me" held for both. A token leaked from one server could be replayed against the other.
- **Fix:** MCP servers require `aud` to be exactly themselves (`exclusive_audience`). Proven with unit, contract and E2E tests against real Keycloak.
- **Lesson:** "one token per resource" must be enforced by the resource server, not left as a client convention.

## D-07: A spec said "every invocation is audited", but the architecture made that impossible (design, found by both reviewers)
- **What failed:** the SDK rejects missing scopes (403) and invalid arguments before the tool body runs, and the audit lived in the tool body.
- **Fix:** the spec now states exactly what is audited. Durable auditing of rejections is planned for Phase 4. A test asserts the current behaviour, so a change is visible.
