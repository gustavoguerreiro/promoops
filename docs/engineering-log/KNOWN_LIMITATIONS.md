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
- No rate limiting yet (planned with Redis, Phase 5). Bounded inputs, the 4 MiB body limit and the statement timeout are the current controls.
- Containers run read-only, non-root and with all capabilities dropped in Compose. No image scanning has been run yet.
- **All services connect to PostgreSQL as the bootstrap superuser** (review L-2). A least-privilege app role and a separate migrator role are planned for Phase 4.
- **Requests rejected before the tool body are not durably audited** (review M-1): transport 401/403 and SDK schema-validation failures. They appear only in the JSON access log, and without the caller's identity. Planned: an `audit_events` table in Phase 4.
- The SDK ignores unknown tool-argument names instead of rejecting them, and echoes the offending input in validation errors (review I-1).
- `/docs` (Swagger UI) is unauthenticated and loads JavaScript from a CDN without SRI. This is acceptable only for local development (review I-4).
- On the MCP server, token expiry is checked strictly by the SDK (no leeway); the API allows 30 s of leeway (review F-06).
- Images are pinned by tag, not digest. Compose sets no CPU or memory limits.

## Functional
- **orders-mcp is not customer-scoped yet:** any `orders:read` token sees every customer's orders. Ownership checks arrive with customer assignments in Phase 4.
- There is no circuit breaker in front of the ERP: bounded retries and timeouts only (spec 2a §14).
- zeep parses ERP responses synchronously on the event loop. The 1 MiB response cap bounds the stall, but it is not zero.
- The simulator's PO 99906 flaky behaviour is per-process state, so its test assumes a fresh simulator per session.
- zeep loads the (local) WSDL synchronously while orders-mcp starts. This is a one-off at startup, not on the request path.
- The allocation plan may choose a warehouse whose data is stale. Staleness is reported (`stale_data`, a note) but does not change the decision. This policy awaits a decision (see `docs/PROJECT_STATUS.md`).
- Warehouse selection ignores shipping distance. Proximity arrives with the logistics integration.
- The REST API has no client in Keycloak that obtains the `promoops-api` audience yet. API auth is verified with locally minted tokens in tests, not with Keycloak.

- Freight is quoted per origin warehouse. Combining a split-shipment allocation plan with several per-origin quotes is Phase 3 (the quotation workflow).
- The business calendar's holidays come from configuration (`PROMOOPS_BUSINESS_HOLIDAYS`); there is no holiday table yet. Carrier transit days are trusted as business days.
- The carrier simulator's 429 trigger (destination 00429) alternates per process, like the ERP's flaky 503.

- Check constraints created by migrations 0001/0002 carry a doubled `ck_<table>_` prefix in the database (Alembic naming convention applied twice). This is harmless; 0003 onwards uses `op.f()`. A rename migration can clean it up.

- `price_product` is a price breakdown, not a quote: no persistence, expiry or approval yet (Phase 3/4). Freight is priced separately by logistics-mcp.
- Catalog reads are not cached yet; Redis caching with freshness metadata is planned for Phase 5.

- Object storage: the read-only identity may call `ListMultipartUploads` on the asset bucket (would reveal in-progress upload keys); `ListBuckets` succeeds but returns no names (ADR-0008). Presigned links are bearer capabilities valid for up to 5 minutes once issued.
- Integrity relies on the S3 ETag being the MD5 of a single-part upload. Multipart or KMS-encrypted uploads would need a stored checksum instead (e.g. S3 `ChecksumSHA256`).
- Locally, SeaweedFS stands in for S3. Production uses Amazon S3 with IAM (Phase 6). Its unauthenticated internals are reachable only on loopback inside its container.

## Testing
- Tests that need PostgreSQL are skipped with an explicit reason if Docker is unavailable.
- JWKS fetching is replaced by an in-memory transport in the unit, contract and API suites. Real Keycloak JWKS is covered only by `make test-e2e`.
- No load or performance tests yet (NFR-07 is a target, not a measured result).

## Environment
- Developed and verified on Windows 11 with Docker Desktop and Python 3.13 (uv-managed). It has not been verified on Linux or macOS hosts yet.
