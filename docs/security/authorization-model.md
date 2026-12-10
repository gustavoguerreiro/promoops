# Authorization Model

Status:
- Phase 1 subset (inventory scope, machine identity): implemented.
- Everything else: specified, not implemented.

## Layers

1. **Authentication**: a JWT signed by Keycloak (RS256), checked for `iss`, `exp`, `nbf` and `iat` sanity.
2. **Audience**: the token must be issued for *this* resource (`aud` contains the server's resource URI or the API audience). This blocks lateral token reuse.
3. **Scope**: OAuth scopes in the `scope` claim gate capabilities (verbs on domains).
4. **Business permission / ownership**: domain services check resource ownership (customer assignment) and state preconditions (e.g. approval exists, is unexpired and matches the digest). This layer is **not** expressible in scopes.

A JWT alone never authorizes an action. Layers 3 and 4 run at the server that owns the resource.

## Scopes

| Scope | Grants | Agent identity may hold? |
|---|---|---|
| `inventory:read` | Stock, warehouses, production capacity | yes |
| `catalog:read` | Products, decoration, pricing, artwork links | yes |
| `orders:read` | Order status, POs | yes (customer-filtered) |
| `orders:draft` | Create PO drafts | yes |
| `orders:request_approval` | Submit a draft for approval | yes |
| `orders:approve` | Approve or reject | **never** (human session via API only) |
| `orders:execute` | Execute an approved PO | yes, but useless without a valid approval |
| `logistics:read` | Shipping cost, ETA, tracking | yes |
| `crm:read` | Customer profile and history (assigned customers only) | yes |
| `crm:tickets:create` | Create a support ticket | yes |
| `audit:read` | Audit trail | no |

## Roles → scopes (Keycloak realm roles map to client scopes)

| Role | Scopes |
|---|---|
| sales_rep | inventory:read, catalog:read, orders:read, orders:draft, orders:request_approval, logistics:read, crm:read |
| support_rep | orders:read, logistics:read, crm:read, crm:tickets:create |
| warehouse_operator | inventory:read, catalog:read, logistics:read |
| operations_manager | all `*:read`, orders:approve, orders:execute |
| security_auditor | audit:read |
| monitoring_agent (service account) | inventory:read, orders:read, logistics:read |
| administrator | realm administration only. **No** business scopes by default |

## Delegation (Phase 4)

The agent acts **on behalf of** the signed-in user:
1. The browser holds a user token for audience `promoops-api`.
2. The API/agent performs RFC 8693 token exchange at Keycloak. The requested audience is a specific MCP server; the requested scopes are intersected with the user's.
3. The MCP server receives a token whose `sub` is the user, `azp`/`act` is the agent client, and `aud` is itself.

Effective permissions are therefore ⊆ the user's permissions **and** ⊆ the agent client's allowed scopes. The agent can never exceed either.

## Phase 1 (implemented)

- inventory-mcp requires `inventory:read` server-wide (SDK → 403), and checks it again inside the tool.
- The demo client is a confidential Keycloak client (`promoops-demo-agent`) using `client_credentials`, with `inventory:read` only.
- A second client (`promoops-no-scope-client`) exists to demonstrate 403.
