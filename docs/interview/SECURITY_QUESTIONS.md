# Security questions

Likely questions, a short answer, and where the evidence is. Answer from the code, not from this page: open the file and show it.

**1. How does an MCP server decide whether to accept a call?**
- **Order of checks:** token → issuer and signature → exact audience → scope for this tool → ownership and state in the service.
- **Token validation:** RS256 only, against a pinned JWKS URL, never one named by the token.
- **Audience:** must be exactly this server (`exclusive_audience`). Two independent checks: PyJWT, then the SDK.
- **Scope:** a per-tool scope check runs as defence in depth.
- **Where:** `src/promoops/security/jwt.py`, `src/promoops/security/mcp_auth.py`, `src/promoops/mcp_servers/common.py`; tests `tests/e2e/test_keycloak_e2e.py`, `tests/unit/test_inventory_tool_authz.py`.

**2. A token for the inventory server leaks. What can the attacker do?**
- Read stock, until the token expires. It is rejected by orders, logistics and catalog, because the audience must be exactly the server.
- This was a real defect (D-12): a token requested with two scopes carried two audiences, and both servers accepted it. Fixed with the exclusive audience. Proved by `test_token_with_both_scopes_rejected_by_both_servers` (`tests/e2e/test_keycloak_e2e.py`) and `tests/unit/test_jwt_verifier.py`; `make demo` step 14 shows only the simpler wrong-audience rejection.

**3. How does the agent act for a user without getting more power than the user?**
- RFC 8693 token exchange in Keycloak. The agent swaps the user's token for one per server, with scopes limited to the user's roles.
- The exchange refuses impersonation, audience parameters, service-account subjects and garbage subjects.
- **Where:** `src/promoops/agent/delegation.py`; tests `tests/e2e/test_delegation_e2e.py` (a warehouse operator's run cannot reach orders or the catalog).

**4. Could the agent approve its own purchase order?**
- There is no approval tool.
- `orders:approve` is an API scope, gated to the ops-manager role, and only a human client can hold it.
- The approver must differ from the requester in three places: the service, the SQL `UPDATE` predicate and a database CHECK.
- **Honest limit:** all services use the database owner's credentials (L-2, R7S-02). Code execution inside a pod could bypass the CHECK. The fix is per-service database roles.

**5. How do you defend against prompt injection?**
- **Containment, not detection.** Tool data is returned as data, in fields labelled untrusted.
- No tool takes free text that could become an action. The asset-link tool is hidden from the model.
- Quotes are computed by code from evidence. A grounding check flags figures that appear only in untrusted text.
- A scripted "compromised model" that obeys the seeded injection is tested end to end: its calls are refused and nothing is stored (`make demo` step 25).
- **Accepted risk (R7S-05):** an injection could make the agent send the user's already approved order early. The order itself cannot change.

**6. What stops a generic, dangerous tool?**
- **The rule:** no SQL, shell, URL, path or free-query arguments. Every input has a pattern or bounds, and every output is a Pydantic model.
- The contract tests pin each tool's exact schema, so a widened argument fails CI.
- **Where:** `tests/contract/`.

**7. How is money protected end to end?**
- `Decimal` everywhere, with half-up rounding at defined points. The quote stores an evidence digest.
- The approval binds a canonical payload and its SHA-256 digest. Execution recomputes it from the current draft and refuses a mismatch.
- Only the approved bytes are sent, and the ERP's total is compared on submit and on reconcile.
- **Where:** `src/promoops/purchasing/domain.py`, `src/promoops/purchasing/execution.py`.

**8. What is audited, and what is not?**
- Every tool call that reaches the tool body: subject, client, tool, outcome, error code, latency, sanitized arguments, correlation ID.
- **Not audited durably:** requests refused before the tool body (no token, missing the server-wide scope at the transport, schema violations; a missing per-tool scope is audited as `forbidden`). They appear only in the access log (M-1, open).

**9. How do you handle untrusted XML from the legacy ERP?**
- zeep's defaults allow DTDs and external entities. The adapter sets `forbid_dtd`, `forbid_entities` and `forbid_external`.
- The WSDL is never fetched at runtime.
- Error text is never forwarded, only stable codes.
- Test: an XXE payload maps to `ERP_BAD_RESPONSE` (D-10, `make demo` step 13).

**10. Secrets?**
- `make bootstrap` generates local-only secrets into a git-ignored `.env`. Placeholders live in `.env.example`.
- gitleaks scans the history, and the log formatter redacts secrets.
- On Kubernetes, a Secret is built from `.env` in memory. The AWS design uses Secrets Manager through External Secrets (designed, not applied).

**11. What did the security reviews find that you did not?**
- **R7S-01 (high):** the release workflow could have been driven by a fork's pull request from a branch named `main`. Fixed and tested before anything was pushed.
- **D-31:** a NetworkPolicy allow rule with no `from`.
- **D-12:** the two-audience token.
- **Where:** `docs/reviews/`, `docs/interview/FAILURES_AND_FIXES.md`.

**12. What would you fix first before a real deployment?**
1. Per-service database roles (L-2).
2. Durable audit of refused requests (M-1).
3. A Redis rate limit per user (R7S-04).
4. Customer scoping of order reads (R5-03).
- All four are documented in `docs/engineering-log/KNOWN_LIMITATIONS.md`.
