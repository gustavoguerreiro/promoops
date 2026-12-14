# Known Limitations (end of Phase 1)

## Scope
- Only one MCP server (inventory) and one tool exist.
- Orders, logistics, catalog, the SOAP ERP, REST carrier, GraphQL catalog, S3, the agent, LLM integration, approvals, background jobs, the frontend, Kubernetes, CI/CD and Terraform are **specified or planned, not implemented**.
- No CI has run. The repository has not been pushed anywhere.

## Security
- Keycloak runs in `start-dev` mode over plain HTTP on 127.0.0.1, with `sslRequired: none`. This is not a production configuration.
- Audience binding relies on a Keycloak audience mapper attached to the `inventory:read` scope, not on the RFC 8707 `resource` parameter (ADR-0004). Spec-compliant MCP clients that rely on `resource` will not obtain a correctly audienced token from stock Keycloak.
- Only machine identities (client credentials) are exercised. Human login (Authorization Code + PKCE) and delegated tokens (RFC 8693) are Phase 4.
- Revocation is not checked per request. Tokens remain valid until expiry (5 min).
- `tool_invocations` is an ordinary PostgreSQL table. It is not tamper-proof, and a superuser can alter it.
- Read-tool auditing fails open: an audit write failure is logged and the read still succeeds (documented in `src/promoops/audit.py`).
- **No time-window rate limiting.** Controls: bounded inputs, body limits (4 MiB on the MCP servers, 64 KiB on the API, checked before authentication), the statement timeout, and per-process caps on concurrent agent runs (4 per process, 2 per user). Those caps multiply with API replicas under the HPA, and a user can run sequential runs without limit, each costing money in `anthropic` mode. Planned fix: a Redis token bucket per user (review R7S-04).
- Containers run read-only, non-root and with all capabilities dropped in Compose. No image scanning has been run yet.
- **All services connect to PostgreSQL as the database owner** (review L-2, open since Phase 1). Since Phase 4 this gates money, not only audit rows: code execution inside any pod (even inventory-mcp) could drop the self-approval CHECK and write an `APPROVED` row whose payload and digest agree, and the requester's agent would then send it (review R7S-02). The fix is a migrator role for DDL and per-service roles with table grants (no UPDATE/DELETE on `tool_invocations`, approval decisions writable only by the API), optionally an HMAC over approval decisions with a key only the API holds. Not done in this project.
- **Requests rejected before the tool body are not durably audited** (review M-1): transport 401/403 and SDK schema-validation failures. They appear only in the JSON access log, and without the caller's identity. Still open: an `audit_events` table would close it.
- The SDK ignores unknown tool-argument names instead of rejecting them, and echoes the offending input in validation errors (review I-1).
- `/docs` (Swagger UI) is unauthenticated and loads JavaScript from a CDN without SRI. This is acceptable only for local development (review I-4).
- On the MCP server, token expiry is checked strictly by the SDK (no leeway); the API allows 30 s of leeway (review F-06).
- Images are pinned by tag, not digest. Compose sets no CPU or memory limits.

## Functional
- **Order reads are not customer-scoped:** any `orders:read` holder (sales rep, support agent, ops) sees every customer's orders, through orders-mcp and, since Phase 5, browsable in the dashboard (list, PO lines, totals, PromoOps execution rows). Customer assignments (4b) limit only drafting and approval. Scoping reads needs the customer number on the ERP open-order list and an assignment model for support staff; it is open, not fixed (review R5-03).
- There is no circuit breaker in front of the ERP: bounded retries and timeouts only (spec 2a §14).
- zeep parses ERP responses synchronously on the event loop. The 1 MiB response cap bounds the stall, but it is not zero.
- The simulator's PO 99906 flaky behaviour is per-process state, so its test assumes a fresh simulator per session.
- zeep loads the (local) WSDL synchronously while orders-mcp starts. This is a one-off at startup, not on the request path.
- The allocation plan may choose a warehouse whose data is stale. Staleness is reported (`stale_data`, a note) but does not change the decision. This policy awaits a decision (see `docs/PROJECT_STATUS.md`).
- Warehouse selection ignores shipping distance. Proximity arrives with the logistics integration.
- The REST API has no client in Keycloak that obtains the `promoops-api` audience yet. API auth is verified with locally minted tokens in tests, not with Keycloak.

- Freight is quoted per origin warehouse; the Phase 3 quote workflow combines a split allocation into one quote with one consignment per warehouse.
- The business calendar's holidays come from configuration (`PROMOOPS_BUSINESS_HOLIDAYS`); there is no holiday table yet. Carrier transit days are trusted as business days.
- The carrier simulator's 429 trigger (destination 00429) alternates per process, like the ERP's flaky 503.

- Check constraints created by migrations 0001/0002 carry a doubled `ck_<table>_` prefix in the database (Alembic naming convention applied twice). This is harmless; 0003 onwards uses `op.f()`. A rename migration can clean it up.

- `price_product` is a price breakdown, not a quote. Persisted, expiring fulfillment quotes come from the Phase 3 workflow; approval is Phase 4.
- Catalog reads are not cached (the Redis cache covers ERP reads only).

- Object storage: the read-only identity may call `ListMultipartUploads` on the asset bucket (would reveal in-progress upload keys); `ListBuckets` succeeds but returns no names (ADR-0008). Presigned links are bearer capabilities valid for up to 5 minutes once issued.
- Integrity relies on the S3 ETag being the MD5 of a single-part upload. Multipart or KMS-encrypted uploads would need a stored checksum instead (e.g. S3 `ChecksumSHA256`).
- Locally, SeaweedFS stands in for S3. Production uses Amazon S3 with IAM (Phase 6). Its unauthenticated internals are reachable only on loopback inside its container.

## Agent (Phase 3)
- **Live LLM test:** the Anthropic provider is verified against a mocked HTTP transport only. The opt-in `live_llm` test is paid and has **not** been run without explicit approval, so behaviour on the real model (tool choice, answer quality, actual token use and cost) is unverified.
- **Scripted provider:** it is a simulation. It recognises three scenarios by regular expressions and renders answers from templates. It demonstrates the plumbing and the controls, not language understanding.
- **Grounding check:** a heuristic. It compares figures in the answer with figures in trusted tool fields, the question and the business date.
  - It misses paraphrased figures ("two thousand") and does not flag figures that also happen to appear in trusted data.
  - It ignores integers up to 12 (counts).
  - It warns; it does not block the answer.
- **Calendars:** the quote's deadline maths uses the agent's business calendar, and delivery dates come from logistics-mcp's. Both read the same holiday setting (`business_holidays`). If they diverge, the quote is rejected because the carrier ship date does not match the planned one, rather than silently computed wrong.
- **Freight:** charged on full cartons, from the catalog's master-carton data. Consignments over the carrier's limits (500 cartons or 20,000 lb) need manual freight planning (`SHIPMENT_EXCEEDS_CARRIER_LIMITS`).
- **Assumptions:** production is assumed to start on the first business day on or after today, with artwork approved today. Production capacity is not modelled.
- **Tokens:** MCP tokens are fetched when a run starts and are not refreshed during it. A run is bounded by its 180 s budget; Keycloak tokens last longer.
- **No HTTP endpoint for the agent yet:** CLI, demo and tests only. The chat UI and user-delegated tokens (token exchange) are Phases 4–5. Runs are attributed to the machine client (`requested_by`), not to a person.
- **Unrecorded spend:** attempts the Anthropic SDK aborts (timeouts and retries) report no usage, so estimated cost can understate real spend slightly. The run timeout bounds the wall clock, and the SDK makes at most one retry.
- **Evidence digest:** it proves the stored evidence is unchanged, not that stored totals follow from it. Phase 4 must recompute the quote from the evidence before drafting a PO (review R3-12).
- **Multi-scope tokens:** the agent client can mint a token with several scopes (several audiences). MCP servers reject such tokens (exclusive audience); the client itself is not restricted further.
- **Prompt caching** is requested (automatic caching on a stable tools + system prefix), but cache hit rates have not been measured.

## Identity and delegation (Phase 4a)
- **Delegated token lifetime:** delegated MCP tokens have a fresh 5-minute lifetime and can outlive the user's access token. Revoking access means ending the user's Keycloak session. Chained re-exchange by the holder of the `promoops-agent` secret is possible within the session (spec 4a §9).
- **Demo users:** synthetic, sharing one generated password.
- **Test-only client:** `promoops-e2e-login` enables the password grant. It lives in the same realm file; nothing yet strips it from a deployment realm (Phase 6).

## Drafts and approvals (Phase 4b)
- **Approver scope:** every operations manager sees and can decide every approval; there is no per-customer approver scoping. Two synthetic managers exist.
- **Immutability:** draft content and approval payloads are not immutable at the DB level. Tampering is detected (`integrity_verified`, `APPROVAL_INTEGRITY_ERROR`, quote replay) rather than prevented.
- **Rule changes:** a change to pricing or calendar rules makes older quotes fail recomputation (`QUOTE_INTEGRITY_ERROR`). This fails closed, but the user must re-quote.
- **No credit limits or per-customer pricing agreements** yet.
- **No unified `audit_events` table yet:** decisions live on the approval row and in the logs.

## Execution (Phase 4c)
- **Exactly-once is not claimed:** delivery is at-least-once, made idempotent by the ERP's client-reference key. The simulator implements that key; a real ERP must too.
- **Reconciliation** runs every minute (Phase 5 beat schedule) and on demand (`make reconcile`).
- **Delegated orders tokens** carry `orders:execute` whenever the user's role allows it. Executing needs the UUID of the user's own approved order (review R4c-10).
- **Lost precision on read-back:** the legacy ERP stores 4-decimal unit prices. Charges are sent as one unit, so lines read back from the ERP still sum to the approved total.

## Background jobs and dashboard (Phase 5)
- **No PO-to-shipment link:** the synthetic ERP does not carry tracking numbers, so the Orders page looks shipments up by tracking number (or from the open shipment exceptions) rather than showing them on the order. Adding the link would change the SOAP contract, which is outside Phase 5.
- **Dashboard bundle:** one JavaScript bundle (about 600 kB before compression); route-level code splitting is not done.
- **Tokens in session storage:** `oidc-client-ts` keeps the access and refresh tokens in `sessionStorage` for the tab's lifetime. An XSS in the dashboard could read them. Mitigations: the app renders no HTML from data (no `dangerouslySetInnerHTML`), and since 6a the container sends a strict CSP (`script-src 'self'`, exact `connect-src`). `style-src` allows inline styles, which the UI components set.
- **Overview counts come from the last successful job run**, not a live query: they can be up to one schedule interval (60 s) old, and each panel shows its age.
- **Inventory list cap:** the dashboard inventory list returns at most 200 rows; with `low_stock_only` the filter is applied after the cap. The seed has 17 positions, so this does not bite here.
- **Requester names:** approvals and audit show the requester's subject ID (shortened), not a display name; the API has no user directory endpoint.
- **The API and the worker share one ERP account**, the same account orders-mcp uses to submit approved POs; the simulator has no read-only user. The API never submits, but its credentials could. The API no longer receives the catalog key. Dashboard reads of ERP and carrier data go through the shared services, not MCP, so they appear in the API's structured request log, not in `tool_invocations` (review R5-04).
- **Single-flight is per API process:** concurrent cache misses in one process share one ERP scan; several API replicas would each scan once.
- **History tables have no retention yet:** `job_executions` and `integration_checks` grow by about 10 rows a minute. They are indexed by (name, time); pruning is Phase 6/7 work. LLM-usage daily buckets use UTC dates.
- **LLM usage page** reports what the run records hold. Scripted runs are labelled simulated and cost nothing; no paid model run has been made (see `live_llm`).

## Observability (Phase 6a)
- **Local stack only, in memory:** Prometheus keeps 2 days in tmpfs, and Jaeger keeps traces in memory. Both lose their data on restart. There are no alerting rules or Alertmanager; the dashboards and runbooks are for a person looking.
- **Tracing is opt-in** (`make obs-up`). Without it, logs carry correlation IDs only.
- **No worker SQL spans:** the worker creates a database engine per run, which the SQLAlchemy instrumentor cannot attach to repeatedly. Its spans cover Celery tasks and upstream HTTP calls.
- **MCP transport rejections are not traced:** the MCP client's HTTP stack sends no `traceparent`; traces join through the MCP `_meta` field, after authentication. Those rejections still appear in the metrics (`promoops_auth_failures_total`) and in the servers' logs.
- **Redaction is pattern-based:** the span exporter masks this domain's identifier shapes (PO, tracking, customer, factory order numbers, UUIDs) and drops URLs and client attributes. A new kind of identifier needs a new pattern.
- **Auth-failure metrics count by status:** any 403, including a business refusal such as self-approval, counts as `forbidden`. The API logs the stable code of each refusal.

## Kubernetes and GitOps (Phase 6b)
- **Local cluster only.** The Kind cluster runs the whole platform, including the databases, Keycloak (dev mode) and the simulators. Staging values describe the AWS shape (RDS, ElastiCache, S3, an external identity provider, an ingress controller) and are **validated, not deployed**.
- **Not at the same time as Compose** on an 8 GB Docker: `make down` before `make k8s-up`. The ports differ, so both can stay installed.
- **After the host sleeps,** the Kind control plane can lose its internal credentials: controllers fail with `Unauthorized` and pods stop being created. `docker restart promoops-control-plane` recovers it. Seen in practice during Phase 6b.
- **Third-party images are pulled by the Kind node** from their public registries. `kind load` cannot import multi-platform images from Docker Desktop's containerd image store.
- **kubeconform validates against Kubernetes 1.33 schemas,** the newest it publishes; the cluster runs 1.37.
- **GitOps source is a local mirror:** Argo CD pulls from a Git daemon serving a git-ignored snapshot of the chart, not from GitHub. Nothing is pushed. In a real setup the repository URL in `infrastructure/gitops/` points at the remote, and CI updates the digests by pull request.
- **HPAs on one node** show the mechanism (the API's HPA reads real CPU metrics), not capacity. Ingress and TLS are staging-only.
- **Rollback across a migration** needs expand/contract migrations. A rolled-back pod refuses a schema newer than its own unless `migrations.allowNewerSchema` is set. The project's migrations have not been audited for expand/contract yet.
- **The local Git daemon installs `git-daemon` from Alpine's repository when it starts** (the base image is pinned by digest, the package is not), so it needs the network on every restart. It serves plaintext `git://`, read-only, on the Kind Docker network only.
- **Staging values are a target shape:** they render and validate, but use placeholder hosts, account IDs and digests.

## CI and AWS (Phase 6c)
- **The workflows have never run on GitHub:** the repository has not been pushed (that needs Gustavo's approval). They are validated with actionlint, and every `make` target they call has run locally with a developer `.env` (CI-specific differences were reviewed, R6c-01/07, but only a real run proves them).
- **Terraform is validated, not planned or applied.** Placeholder account ID and hosts. The EKS Kubernetes version (`1.34`) and instance types need checking against the account's region before a real plan.
- **External Secrets and the ingress controller are assumed on the cluster;** their installation is not defined yet.
- **Promotion pull requests** opened with `GITHUB_TOKEN` do not trigger CI, and the repository must allow Actions to create pull requests. Use a GitHub App token for that step before relying on it (review R6c-05).
- **Images are published to GHCR,** which staging pulls from (a pull secret if the packages are private). ECR repositories are defined for a later switch to an OIDC-authenticated push.
- **EKS access:** the API endpoint is private (reachable only from inside the VPC), and the Terraform applier gets cluster admin through the module's creator option. Production should use explicit access entries.
- **No restore drills** for RDS or S3 have been run (assumptions in `docs/infrastructure/aws.md`).
- **Two scoped scan exceptions** (`docs/security/scan-exceptions.md`): Keycloak's writable root filesystem (Kind only), and the EKS module's default node egress.

## Hardening (Phase 7a)
- **An injection can make the agent send an approved order early** (review R7S-05, accepted): `submit_approved_purchase_order` is on the model allowlist, so injected text read in a later run could make the agent send its own user's *approved* order before the user chose to. It cannot change the order, its amount or its recipient. A stricter design makes sending a human action in the dashboard.
- **History tables have no retention:** tool invocations, job runs and integration checks grow without bound (R5-14). The 7a indexes keep the measured reads fast at months of volume, but storage keeps growing.
- **The loose index scan for integrations** assumes few distinct integrations (five today). Its cost grows with their number, not with the history.

## Testing
- Tests that need PostgreSQL are skipped with an explicit reason if Docker is unavailable.
- JWKS fetching is replaced by an in-memory transport in the unit, contract and API suites. Real Keycloak JWKS is covered only by `make test-e2e`.
- **Performance figures:** single runs on one Windows laptop, with the load generator on the same machine (`docs/performance/RESULTS.md`). They show NFR-07 met there and the effect of the 7a changes. They are not a capacity statement for any other environment.
- **Failure injection** (`make test-failure`) covers one dependency down at a time, stopped cleanly. It does not cover slow or flapping dependencies, network partitions, or several failures at once.

## Environment
- Developed and verified on Windows 11 with Docker Desktop and Python 3.13 (uv-managed). It has not been verified on Linux or macOS hosts yet.
