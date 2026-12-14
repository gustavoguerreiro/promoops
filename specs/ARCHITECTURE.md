# Architecture Specification

Status: **Implemented** through Phase 6 (each phase's status and evidence: `docs/PROJECT_STATUS.md`). Last updated: 2026-12-13 (review R7A-09).

## 1. Principles

1. **Deterministic core, probabilistic edge.** The LLM interprets intent, selects tools and explains results. Business rules, money, authorization and state transitions live in Python domain code.
2. **Enforce at the boundary that owns the resource.** Each MCP server and the API validates tokens and scopes itself. Hiding tools from the model is a usability feature, not a security control.
3. **One domain implementation, many transports.** The FastAPI routes and the MCP tools call the same application services.
4. **Modular monolith codebase, separately deployable processes.** A single Python distribution (`promoops`) contains bounded modules. Each MCP server and the API run as their own process and container (ADR-0001).
5. **Simulations are real services.** Integration simulators are separate network services with real protocols (SOAP, REST, GraphQL, S3), never stubs inside the agent.

## 2. System context

```mermaid
flowchart LR
    U[Employee<br/>browser] -->|OIDC login, HTTPS| PO[PromoOps platform]
    MA[Monitoring agent<br/>service identity] --> PO
    PO -->|OIDC / JWKS| IDP[Keycloak<br/>identity provider]
    PO -->|SOAP 1.1| ERP[(Legacy ERP<br/>simulator)]
    PO -->|REST| CAR[Carrier API<br/>simulator]
    PO -->|GraphQL| CAT[Catalog service<br/>simulator]
    PO -->|S3 API| S3[(SeaweedFS / S3)]
    PO -->|HTTPS, optional| LLM[Anthropic API]
```

## 3. Containers (target)

```mermaid
flowchart TB
    subgraph Client
      FE[React dashboard<br/>Phase 5]
    end
    subgraph App[Application tier]
      API[FastAPI api<br/>Phase 1]
      AG[Agent orchestrator<br/>Phase 3]
      WK[Celery worker + beat<br/>Phase 5]
    end
    subgraph MCP[MCP tier]
      INV[inventory-mcp<br/>Phase 1]
      ORD[orders-mcp<br/>Phase 2]
      LOG[logistics-mcp<br/>Phase 2]
      CATM[catalog-mcp<br/>Phase 2]
    end
    subgraph Data
      PG[(PostgreSQL)]
      RD[(Redis<br/>Phase 5)]
    end
    subgraph Sim[Integration simulators]
      ERP[legacy-erp SOAP]
      CAR[carrier REST]
      GQL[catalog GraphQL]
      S3[(SeaweedFS, S3 API)]
    end
    KC[Keycloak]
    FE --> API
    API --> AG
    AG -->|MCP Streamable HTTP + bearer| INV & ORD & LOG & CATM
    INV --> PG
    ORD --> PG
    ORD --> ERP
    LOG --> CAR
    CATM --> GQL
    CATM --> S3
    WK --> PG
    WK --> RD
    API --> PG
    API -.JWKS.-> KC
    INV -.JWKS.-> KC
```

## 4. Components of the Phase 1 slice

```mermaid
flowchart LR
    subgraph inventory-mcp process
      T[MCP transport<br/>SDK MCPServer + Streamable HTTP] --> AUTH[JwtTokenVerifier<br/>promoops.security]
      T --> TOOL[check_stock_availability tool<br/>promoops.mcp_servers.inventory]
      TOOL --> AZ[require_scopes]
      TOOL --> SVC[InventoryService<br/>promoops.inventory.service]
      TOOL --> AUD[ToolInvocationRecorder<br/>promoops.audit]
      SVC --> REPO[SQLAlchemy queries<br/>promoops.inventory.repository]
      SVC --> DOM[Allocation rules<br/>promoops.inventory.domain]
    end
    subgraph api process
      R[FastAPI router /api/v1/inventory] --> AUTH2[JwtTokenVerifier]
      R --> SVC2[InventoryService]
    end
    REPO --> PG[(PostgreSQL)]
    SVC2 --> PG
    AUD --> PG
```

`promoops.inventory.domain` is pure Python with no I/O. It is exhaustively unit-tested.

## 5. Authentication sequence (Phase 1: machine identity)

```mermaid
sequenceDiagram
    participant C as MCP client (demo / agent)
    participant KC as Keycloak
    participant S as inventory-mcp
    C->>S: POST /mcp (no token)
    S-->>C: 401 WWW-Authenticate: Bearer resource_metadata=".../.well-known/oauth-protected-resource/mcp"
    C->>S: GET /.well-known/oauth-protected-resource/mcp
    S-->>C: {resource, authorization_servers:[KC issuer], scopes_supported}
    C->>KC: POST /token (client_credentials, scope=inventory:read)
    KC-->>C: JWT (iss=KC, aud=inventory-mcp resource URI, scope)
    C->>S: POST /mcp Authorization: Bearer JWT
    S->>KC: GET JWKS (cached, rate-limited refresh)
    S->>S: verify RS256 signature, iss, aud, exp, nbf, scope
    S-->>C: 200 tool result
```

Phase 4 adds human login (Authorization Code + PKCE in the browser). The agent then obtains **per-MCP-server, audience-restricted tokens on behalf of the user** using OAuth 2.0 Token Exchange (RFC 8693, supported by Keycloak). The user's API token is never forwarded to an MCP server (no token passthrough). See [ADR-0004](../docs/adr/0004-authentication-and-token-audiences.md).

## 6. MCP tool invocation sequence

```mermaid
sequenceDiagram
    participant A as Agent / client
    participant S as inventory-mcp
    participant V as Token verifier
    participant Svc as InventoryService
    participant DB as PostgreSQL
    A->>S: tools/call check_stock_availability {sku, quantity}
    S->>V: verify bearer token
    V-->>S: AccessToken(subject, client_id, scopes)
    S->>S: SDK validates arguments (Pydantic model behind inputSchema)
    S->>S: require_scopes(inventory:read)
    S->>Svc: check_availability(sku, qty, filters)
    Svc->>DB: SELECT variant + levels (parameterized)
    Svc->>Svc: allocation rules (pure)
    S->>DB: INSERT tool_invocations (outcome, latency)
    S-->>A: structuredContent + text summary
```

## 7. Quotation workflow (Phase 3, implemented)

The model chooses tools and explains. The quote itself is a deterministic workflow tool in the orchestrator that makes fixed MCP calls with per-server tokens (spec `features/3-agent-orchestration.md`).

```mermaid
sequenceDiagram
    participant U as User
    participant AG as Orchestrator + LLM
    participant CAT as catalog-mcp
    participant INV as inventory-mcp
    participant LOG as logistics-mcp
    participant DB as agent_runs / quotes
    U->>AG: "2,000 blue bottles to Miami in 10 business days?"
    AG->>CAT: search_products(text, color)            [model-chosen]
    AG->>CAT: get_decoration_options(product_code)    [model-chosen]
    AG->>AG: quoting__prepare_fulfillment_quote(sku, qty, method, ZIP, days)   [inputs only]
    AG->>CAT: price_product / get_product_details     [workflow]
    AG->>INV: check_stock_availability (split allowed) [workflow]
    AG->>LOG: calculate_shipping_cost per allocated warehouse, ship date = production end [workflow]
    Note over AG: Decimal totals, business-day deadline, service selection, verdict, evidence digest
    AG->>DB: quote (FEASIBLE/AT_RISK) + run + steps
    AG-->>U: verdict + figures + freshness + assumptions + offer to draft PO
```

## 8. Purchase order approval (Phase 4, implemented)

```mermaid
sequenceDiagram
    participant AG as Agent (user-delegated token)
    participant ORD as orders-mcp
    participant M as Manager (browser)
    participant API as API
    participant ERP as Legacy ERP
    AG->>ORD: create_purchase_order_draft(quote_id)   [orders:draft]
    AG->>ORD: submit_purchase_order_for_approval(draft_id) [orders:request_approval]
    ORD->>ORD: canonical payload + SHA-256 digest stored on ApprovalRequest
    M->>API: POST /approvals/{id}/approve  [orders:approve, approver != requester]
    API->>API: atomic transition PENDING→APPROVED (digest, amount, expiry)
    AG->>ORD: submit_approved_purchase_order(approval_id, idempotency_key) [orders:execute]
    ORD->>ORD: recompute digest; must equal approved digest; claim execution row (unique key)
    ORD->>ERP: SubmitPurchaseOrder (timeout)
    alt response lost / timeout
      ORD->>ORD: state EXECUTION_UNCERTAIN → reconciliation job queries ERP by client reference
    end
```

## 9. Kubernetes deployment (Phase 6, implemented)

```mermaid
flowchart TB
    subgraph kind cluster
      ING[NodePort on Kind / Ingress on staging] --> APIS[api Deployment + HPA, runs the agent]
      APIS --> INVS[inventory-mcp] & ORDS[orders-mcp] & LOGS[logistics-mcp] & CATS[catalog-mcp]
      WRK[worker + beat] --> ORDS
      MIG[migrate Job: plain Job on Kind, PreSync hook on staging]
      NP[NetworkPolicies: default deny, allow-listed flows; PSA restricted]
    end
    ARGO[Argo CD] -->|sync Helm chart + env values| kind
    INVS --> PG[(PostgreSQL)]
```

## 10. Trust boundaries

```mermaid
flowchart LR
    subgraph TB1[Untrusted]
      UIN[User text]
      LLMOUT[LLM output / tool-call arguments]
      EXT[Data from integrations:<br/>product descriptions, ERP notes]
    end
    subgraph TB2[Policy enforcement]
      MCPS[MCP servers:<br/>token + scope + schema + resource checks]
      APIB[API: token + scope + ownership]
    end
    subgraph TB3[Trusted core]
      DOMAIN[Domain services, approvals, idempotency]
      DB[(PostgreSQL)]
    end
    UIN --> LLMOUT --> MCPS --> DOMAIN --> DB
    EXT --> MCPS
    APIB --> DOMAIN
```

Everything left of the enforcement tier is assumed hostile, **including the LLM**. The enforcement tier never trusts a claim about identity, approval or amount that arrives in tool arguments; those come from verified tokens and database state.

## 11. Gateway decision

There is no custom MCP gateway (ADR-0003). Each MCP server is an OAuth resource server with its own audience. A gateway would centralize routing and token handling, but it would also:
- hold broad credentials;
- become a token-passthrough risk;
- duplicate Keycloak and ingress features.

Revisit this if the number of MCP servers or tenant policy requirements grow.
