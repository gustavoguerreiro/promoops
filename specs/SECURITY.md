# Security Specification

This spec states the binding security requirements. Rationale and detail live in `docs/security/`:
- [Threat model](../docs/security/threat-model.md)
- [Authorization model](../docs/security/authorization-model.md)
- [Data classification](../docs/security/data-classification.md)
- [Security test plan](../docs/security/security-test-plan.md)

## Binding requirements

- SEC-01: Every MCP server and the API act as OAuth resource servers. They verify RS256 JWTs against a pinned JWKS URL, enforce exact `iss`, an `aud` that includes their own identifier, `exp`/`nbf` with ≤ 30 s leeway, and required scopes.
- SEC-02: Identity, approval status, amounts and customer ownership are taken only from verified tokens and database state, never from tool arguments or model output.
- SEC-03: No tool accepts SQL, shell commands, URLs, filesystem paths or unrestricted query languages.
- SEC-04: Financially sensitive execution requires a human approval bound to a canonical payload digest, amount, currency and expiry. Execution is idempotent, and uncertain outcomes are reconciled rather than blindly retried (Phase 4).
- SEC-05: Secrets are never committed, logged, placed in prompts or returned by tools. Local development uses `.env` (git-ignored); deployment uses K8s Secrets sourced from AWS Secrets Manager.
- SEC-06: Errors returned to clients contain a stable code and a correlation ID, never stack traces, SQL or upstream payloads.
- SEC-07: MCP transports enforce Host/Origin allow-lists (DNS-rebinding protection) and request-size limits.
- SEC-08: All data from users, the LLM and integrations is untrusted. Enforcement code never branches on instructions contained in it.
- SEC-09: Security properties are proven by tests at the enforcement boundary, not by model refusal.
