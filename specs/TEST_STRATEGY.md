# Test Strategy

## Layers

| Layer | Location | Infrastructure | What it proves |
|---|---|---|---|
| Unit | `tests/unit` | none | Pure domain rules (allocation, staleness), token verification edge cases, validation, error mapping, log redaction |
| Integration | `tests/integration` | PostgreSQL 17 via Testcontainers | Alembic migrations apply cleanly, seed is idempotent, repository queries and service behaviour run against real SQL |
| Contract (MCP) | `tests/contract` | Real PostgreSQL + the real inventory-mcp ASGI app served by uvicorn on a loopback port + the real SDK `Client` over Streamable HTTP | Discovery, schemas, valid and invalid calls, 401/403 behaviour, Origin checks, protocol-version header handling, absence of generic tools |
| API | `tests/integration/test_api.py` | Real PostgreSQL + FastAPI via `httpx.ASGITransport` | Health, auth and the availability endpoint |
| E2E (local stack) | `tests/e2e` (marker `e2e`) | `docker compose` stack with real Keycloak | Real Keycloak-issued tokens are accepted (right audience and scope) or rejected (missing scope) by the containerized MCP server |

Tests that need Docker are skipped with an explicit reason when Docker is unavailable; they never pass vacuously. `make test` runs unit + integration + contract. `make test-e2e` needs `make up`.

## Tokens in tests

Contract and API tests mint RS256 JWTs with a key pair generated per test session. The verifier fetches the JWKS through an injected `httpx.AsyncClient` with a `MockTransport` that serves the test public key. What this covers and what it doesn't:
- Signature, issuer, audience, expiry and scope validation are fully real.
- The JWKS *network fetch* is the only thing substituted.
- The E2E suite covers it against real Keycloak.

## Rules

- No test mocks the MCP transport in tests whose purpose is to prove MCP behaviour.
- Every bug fix lands with a regression test that fails without the fix.
- Financial and authorization state transitions need both positive and negative tests.
- Coverage is reported (`pytest --cov`), but no threshold is gamed. Critical modules (`inventory.domain`, `security`) are expected to be near-fully covered.
- Load tests (Phase 7) record environment, dataset size, concurrency, duration, throughput, p50/p95/p99 and error rate. Results are never invented.
