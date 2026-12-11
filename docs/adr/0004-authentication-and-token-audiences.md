# ADR-0004: Keycloak, local JWT validation and per-resource audiences

- Status: Accepted (2026-12-10). **Awaiting human confirmation.**
- Context: The MCP authorization spec requires servers to act as OAuth resource servers and to accept only tokens issued for themselves (RFC 8707 audience). Keycloak 26 does not implement the RFC 8707 `resource` parameter natively.

## Decision
1. **Keycloak** is the local IdP. Realm-as-code lives in `infrastructure/keycloak/promoops-realm.json`.
2. Services validate JWTs **locally**:
   - RS256 only.
   - Keys from a **pinned JWKS URL**, not discovered from the token, to prevent attacker-chosen key URLs.
   - Cached for 10 minutes; refresh on unknown `kid` at most once per 30 s.
   - Exact `iss`, required `aud`, `exp`/`nbf`/`iat` checks with 30 s leeway, and `typ == "Bearer"` so that ID or refresh tokens cannot be used as access tokens (review L-4).
   - Note: on the MCP server the SDK re-checks `expires_at` **without** leeway, so expiry is strict there (review F-06).
   - No per-request token introspection (latency, IdP availability coupling). The trade-off is that revocation takes effect only at token expiry, so access tokens stay short-lived (5 min).
3. **Audience binding without RFC 8707**: each resource-specific client scope (e.g. `inventory:read`) carries a Keycloak *audience mapper* that adds the MCP server's resource URI to `aud`. For normal clients, a token can only target inventory-mcp if it was granted `inventory:read`. This is a **per-client configuration property, not a realm-wide invariant**: a client-level audience mapper can add the audience without the scope. The realm's negative-test client does exactly that to demonstrate 403. The scope check is therefore the binding control; the audience is the resource-targeting control (review L-5). This deviation from the MCP spec's `resource` parameter flow is documented here and in the compatibility policy.
4. The SDK's `AuthSettings.validate_token_resource` is set to `True`. The verifier reports the token's **own** `aud` value as `AccessToken.resource`, and the SDK compares it to `resource_server_url`. In normal operation PyJWT has already ensured the expected audience is present, so the SDK check is a **guard against regressions in our verifier**, not an additional runtime control. That it holds on its own is proven by `test_sdk_audience_layer_holds_when_verifier_audience_check_is_disabled`. (An earlier draft reported the *configured* audience here, which made the SDK check vacuous. It was found during Phase 1 review as F-01.)
5. **Exclusive audience on MCP servers:** `aud` must be exactly the server's own resource URI. A token that requested several scopes carries several audiences, and it is rejected by every MCP server. Clients request one token per resource server (review R2a-03). The API keeps the standard "contains" rule.
6. **Delegation** (implemented in Phase 4a, spec 4a): Keycloak 26.4 standard token exchange (RFC 8693) from the user's API token to one single-scope MCP token per server.
   - Client scopes are **role-gated**, so an exchanged token never carries a scope the user's roles do not allow.
   - Exchanged tokens get a fresh 5-minute lifespan bounded by the user's SSO session, not the subject token's expiry (review R4a-01).
   - Bearer tokens are never forwarded across services.

## Alternatives
- Token introspection per request: rejected for latency and availability reasons.
- Opaque tokens plus a gateway: see ADR-0003.
- A custom IdP: never.

## Consequences
- MCP clients that rely on the `resource` parameter flow (spec-compliant auto-discovery clients such as Inspector's OAuth flow) will not get a correctly audienced token from stock Keycloak without extra configuration. The documented Phase 1 workflow uses `client_credentials` with scopes.
