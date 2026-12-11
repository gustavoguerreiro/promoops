# Feature 4b — Purchase-order drafts from quotes, and human approval bound to a payload digest

Status: **Locally verified, Independently reviewed** (2026-12-11; see `docs/reviews/phase-4b-review.md`). Phase 4, slice b. Related: ADR-0005, spec 3 (quotes), spec 4a (identities, delegation), SEC-02, SEC-04, FR-10.

## 1. Problem statement
A feasible quote (spec 3) is where an order starts, but nothing turns it into a purchase order yet. Two things must hold before money moves (execution is 4c):
- a person with authority approves **exactly** the content that will be sent;
- the agent, even one obeying an injected instruction, can neither approve nor alter what was approved.

## 2. Business context [I]
- A sales rep turns a quote into a PO draft for one of **their** customers and requests approval.
- An operations manager reviews the amounts and approves or rejects.
- Approvals expire: prices and carrier rates move, so an approval cannot outlive its quote.
- Nobody approves their own request.

## 3. Functional requirements
| ID | Requirement |
|---|---|
| FR-4b-1 | orders-mcp `create_purchase_order_draft(quote_id, customer_number)` [`orders:draft`]. Allowed only if all of the following hold: (a) the caller owns the quote (`quotes.run_id → agent_runs.requested_by = user:<sub>`); (b) the customer is assigned to the caller (`customer_assignments`); (c) the quote is `FEASIBLE`/`AT_RISK` and not expired; (d) **the quote is recomputed from its stored evidence** and matches (verdict, reasons, totals, shipments, expiry, digest; review R3-12); (e) the row's indexed columns (id, verdict, total, currency, expiry) agree with the verified document. Every value used comes from the verified document, never from row columns (review R4b-01/02). A second call for the same quote with the same customer returns the existing draft (idempotent); a different customer → `DRAFT_EXISTS` |
| FR-4b-2 | Draft content is built by code from the verified quote: merchandise, setup and run-charge lines, one freight line per shipment, amount = quote grand total, currency, ship and deadline dates, and a server-generated `client_reference` (`PRO-` + 10 base32 characters), used as the ERP idempotency key in 4c. The model supplies only the two identifiers |
| FR-4b-3 | orders-mcp `submit_purchase_order_for_approval(draft_id)` [`orders:request_approval`], requester only. It builds the **canonical payload** (versioned schema, sorted keys, no whitespace, Decimal amounts as strings; draft content nested under `content` so it can never override a bound field) and its **SHA-256 digest**. The quote expiry used for the approval comes from the draft content, which the digest binds. It creates an `approval_request` (`PENDING`, amount, currency, `expires_at = min(now + 24 h, quote expiry)`) and moves the draft to `PENDING_APPROVAL`. Idempotent for the same draft |
| FR-4b-4 | API `GET /api/v1/approvals?status=PENDING` and `GET /api/v1/approvals/{id}` [`orders:approve`, human token]. They return the payload, digest, amount, requester, status, expiry, and `integrity_verified`: the stored payload hashes to its digest **and** the draft still produces it (review R4b-04). Pending requests past their expiry are marked `EXPIRED` |
| FR-4b-5 | API `POST /api/v1/approvals/{id}/approve` `{payload_digest, note?}` and `/reject` `{note}` [`orders:approve`, human token]. The approver must send the digest they reviewed. The transition is one atomic `UPDATE … WHERE status='PENDING' AND expires_at > now() AND payload_digest = :d AND requester <> :approver RETURNING`. Every other case maps to a precise error (§5) |
| FR-4b-6 | **Separation of duties:** `approver ≠ requester`, enforced by the API **and** by a DB `CHECK`. The approval scope is granted only to `ops_manager`, and only through the API's human login clients. No MCP tool approves anything, and `promoops-agent` cannot obtain `orders:approve` |
| FR-4b-7 | Agent: the allowlist gains the two drafting tools. For delegated runs, the orders token also requests `orders:draft orders:request_approval` (granted only to roles that hold them). A scripted scenario ("draft a purchase order for quote <id> for customer <C####>") drives both tools |

## 4. Non-functional requirements
- **Digest:** SHA-256 over canonical JSON of schema `promoops.po-approval.v1`. The approval stores the payload and its digest. 4c recomputes the digest from the draft before execution.
- **Transitions** are single SQL statements with status preconditions, so concurrent approve and reject requests produce exactly one winner.
- **Audit:**
  - drafting and submitting are audited by orders-mcp (`tool_invocations`, user `sub` + `promoops-agent`);
  - decisions are recorded on the approval row (`decided_by`, `decided_at`, `decision_note`). Successful and refused decisions are logged (`approval_decision`, `approval_decision_refused`) with the actor, approval ID, error code and correlation ID.
  - A unified `audit_events` table is Phase 5.

## 5. Contracts
**MCP tools** (orders-mcp):
- `create_purchase_order_draft(quote_id: UUID, customer_number: ^C[0-9]{4}$)` returns a `PurchaseOrderDraftView`:
  - `draft_id`, `client_reference`, `status`;
  - `customer_number` and `customer_name`;
  - `quote_id`, `lines[]`, `amount`, `currency`, `ship_date`, `deadline_date`, `created_at`.
- `submit_purchase_order_for_approval(draft_id: UUID)` returns an `ApprovalRequestView`:
  - `approval_id`, `draft_id`, `status`;
  - `payload_digest`, `amount`, `currency`, `expires_at`.

**Tool errors:**

| Code | Meaning |
|---|---|
| `QUOTE_NOT_FOUND` | Unknown quote, or another user's quote (same answer, no oracle) |
| `CUSTOMER_NOT_ASSIGNED` | The customer is not assigned to the caller |
| `QUOTE_NOT_ACTIONABLE` | The verdict is not FEASIBLE or AT_RISK |
| `QUOTE_EXPIRED` | Past the quote's expiry |
| `QUOTE_INTEGRITY_ERROR` | Recomputation does not match, or a row column disagrees with the verified document (audited as `upstream_error`) |
| `DRAFT_EXISTS` | A draft for this quote already exists with another customer |
| `DRAFT_NOT_FOUND` | Unknown draft, or not yours |
| `DRAFT_NOT_SUBMITTABLE` | Wrong status |

**API:** `ApprovalView`
- `approval_id`, `draft_id`, `status`, `requester`;
- `amount`, `currency`, `payload`, `payload_digest`;
- `created_at`, `expires_at`;
- `decided_by`, `decided_at`, `decision_note`.

**API errors (problem+json):**
- 403 `FORBIDDEN` (no `orders:approve`), `HUMAN_TOKEN_REQUIRED`, `SELF_APPROVAL_FORBIDDEN`;
- 404 `NOT_FOUND`;
- 409 `APPROVAL_NOT_PENDING`, `APPROVAL_EXPIRED` (the request is then recorded as EXPIRED), `DIGEST_MISMATCH`, `APPROVAL_INTEGRITY_ERROR` (the payload no longer matches its digest or draft);
- 422 `INVALID_ARGUMENT`.

## 6. Authorization
| Scope | Audience | Roles |
|---|---|---|
| `orders:draft` | orders-mcp | sales_rep, ops_manager |
| `orders:request_approval` | orders-mcp | sales_rep, ops_manager |
| `orders:approve` | promoops-api | ops_manager |

**Ownership checks**, made in the service with the subject from the verified token, never from arguments:
- quote owner;
- customer assignment;
- draft requester.

## 7. Data model changes (migration 0006)
- **`customer_assignments`:** (`subject`, `customer_number`) PK, `customer_name`. Seeded for the synthetic users. Realm user IDs are fixed, so subjects are stable.
- **`purchase_order_drafts`:**
  - `id`, `quote_id` (FK, UNIQUE), `requester`, `customer_number`, `customer_name`, `client_reference` (UNIQUE);
  - `status` ∈ {DRAFT, PENDING_APPROVAL, APPROVED, REJECTED, EXPIRED};
  - `amount` NUMERIC(14,2) ≥ 0, `currency`, `content` JSONB;
  - `created_at`, `updated_at`.
- **`approval_requests`:**
  - `id`, `draft_id` (FK, UNIQUE), `requester`, `payload` JSONB, `payload_digest` (hex 64), `amount`, `currency`;
  - `status` ∈ {PENDING, APPROVED, REJECTED, EXPIRED};
  - `created_at`, `expires_at` > `created_at`;
  - `decided_by`, `decided_at`, `decision_note`.
  - **CHECKs:** `decided_by <> requester`; `decided_by` set ⇔ status ∈ {APPROVED, REJECTED}.

## 8. Failure scenarios
| Scenario | Behaviour |
|---|---|
| Quote tampered in the DB after issue (e.g. `grand_total` edited) | `QUOTE_INTEGRITY_ERROR`; no draft |
| Concurrent approve and reject | One wins; the other gets 409 `APPROVAL_NOT_PENDING` |
| The approver saw an older digest | 409 `DIGEST_MISMATCH` |
| Approval expired before the decision | 409 `APPROVAL_EXPIRED`; status EXPIRED |
| A compromised model tries to approve | No such tool. Its delegated tokens can never carry `orders:approve` (wrong audience and not in the agent client's scopes), and the API requires a human client |

## 9. Security considerations
- The approval binds the **content** (digest), the amount and the expiry, and the approver must echo the digest. A swapped payload is detected at approval (4b) and again at execution (4c).
- The drafting tools take identifiers only; every figure comes from the recomputed quote.
- **Residual risks:**
  - A sales rep can draft any of *their own* quotes for any of *their* customers; there is no credit-limit check (Phase 5+).
  - Every operations manager sees and can decide every approval; there is no per-customer approver scoping. Two managers are seeded, so a manager's own requests can be decided.
  - Draft content and approval payloads are not immutable at the DB level (no trigger). Any change is detected by the integrity check at approval, and again at execution (4c).

## 10. Acceptance criteria
| ID | Criterion |
|---|---|
| AC4b-01 | Rita: quote, then draft for C1001, then submit. The approval is PENDING with the correct amount and digest. Olivia approves with that digest → APPROVED, and a second approve gets 409 (E2E) |
| AC4b-02 | Self-approval is refused by the API (403) and by the DB `CHECK` (integration) |
| AC4b-03 | Ownership and assignment: Rita cannot draft Olivia's quote (`QUOTE_NOT_FOUND`), nor draft for C1003 (`CUSTOMER_NOT_ASSIGNED`). Sam cannot draft (`FORBIDDEN`) |
| AC4b-04 | A tampered stored quote → `QUOTE_INTEGRITY_ERROR` (integration) |
| AC4b-05 | A wrong digest → 409; expired → 409; concurrent decisions → exactly one winner (integration) |
| AC4b-06 | Neither the agent client nor any delegated token can obtain `orders:approve` (E2E) |

## 11. Testing strategy
- **Unit:** canonical payload and digest, replay recomputation, draft content, error mapping.
- **Integration** (real Postgres): services, constraints, concurrency.
- **Contract:** orders-mcp drafting tools with test JWTs; API approval routes.
- **E2E:** the full flow with real users.

## 12. Trade-offs
- **Recompute by replay:** the stored evidence is replayed through the same workflow code, not a second implementation. The replay proves the stored figures follow from the stored evidence under the current rules. A rules change since the quote was issued makes old quotes fail closed (`QUOTE_INTEGRITY_ERROR`), which is the safe direction.
