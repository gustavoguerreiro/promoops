# Business Domain Model — Fictional Distributor/Manufacturer

Every statement in this document is tagged with one of these labels:
- **[V]** Verified public information (see the other research docs).
- **[I]** Industry-standard practice: general knowledge, not sourced from HIT.
- **[A]** Architectural assumption made by this project.
- **[F]** Fictional simulation requirement, invented for the demo.

## The fictional company

**[F]** "PromoOps Demo Co." is a fictional supplier. It manufactures and decorates promotional products (drinkware, bags, writing instruments, apparel accessories) and sells them through distributors. It has nothing to do with HIT beyond being inspired by the same industry.

## Core concepts

| Concept | Meaning | Tag |
|---|---|---|
| Product / variant / SKU | A product (e.g. a 20 oz water bottle) has sellable variants (colour, size). Each variant has a SKU such as `WB-100-BLUE`. Inventory is held per variant | [I] |
| Decoration | Imprinting a customer's logo: screen print, pad print, laser engraving, embroidery, full-colour transfer. Each method has setup charges, per-unit run charges and production time | [I] |
| Imprint location | Where the decoration goes (e.g. "wrap", "front"); constrains size and method | [I] |
| Warehouse | Physical stock location. Stock is reported per warehouse because shipping origin affects freight cost and transit time | [I] |
| On hand / reserved / available | On hand is physical stock. Reserved is stock committed to open orders. Available-to-promise (ATP) is on hand minus reserved | [I] |
| Safety stock | Minimum buffer per SKU per warehouse that normal orders should not consume | [I] |
| Production capacity | Decoration lines have daily unit capacity per method. Lead time depends on queue and capacity | [I] |
| Purchase order | A distributor's order to the supplier: lines, decoration configuration, ship-to, in-hands date | [V] (sendPO shape) |
| Order status | Numeric status codes plus free-text names, reported per factory order | [V] (Order Status 1.0.0 XSD) |
| Shipment | Carrier, tracking number, events, ship and delivery dates | [I] |

## Rules used by the simulation

| Rule | Tag |
|---|---|
| ATP = max(0, on_hand − reserved) | [A] |
| Normal allocation must not consume safety stock. An order that is only satisfiable by consuming safety stock is reported as `REQUIRES_SAFETY_STOCK` (needs a human decision), not as fulfillable | [A] |
| Prefer single-warehouse fulfilment; consider split shipments only when allowed by the request | [A] |
| Inventory data older than a configurable threshold (default 24 h) is flagged stale. Stale data may inform answers but must not authorize sensitive actions without revalidation | [A] |
| Money uses `NUMERIC` with an explicit ISO-4217 currency. Quantities are integers | [A] |
| All timestamps are stored in UTC. Business-day calculations use the facility's IANA time zone | [A] |

## Fictional order status code names

The public Order Status 1.0.0 XSD enumerates numeric `statusID` values but does not name them. The names below are **project-defined fiction [F]**, used only inside the simulated legacy ERP. They are not claimed to match PromoStandards or HIT semantics.

| statusID | Fictional name |
|---|---|
| 10 | Order Received |
| 11 | Order Entry Hold |
| 20 | Order Confirmed |
| 30 | Pre-Production |
| 40 | General Hold |
| 41 | Credit Hold |
| 42 | Proof Hold |
| 43 | Art Hold |
| 44 | Back Order Hold |
| 60 | In Production |
| 70 | In Storage |
| 75 | Partial Shipment |
| 80 | Complete |
| 99 | Canceled |

## Seed data scenarios

Implemented in `src/promoops/db/seed.py` (Phase 1). The warehouses are fictional: ORL-01 Orlando FL, DAL-01 Dallas TX, ATL-01 Atlanta GA, CHI-01 Chicago IL and RNO-01 Reno NV. They deliberately do not mirror any real company's facility list.

| Scenario | Data | Expected result | Phase |
|---|---|---|---|
| Sufficient single-warehouse stock | `WB-100-BLUE` × 2,000 | `FULFILLABLE_SINGLE_WAREHOUSE` from ORL-01 | 1 |
| Split-warehouse fulfilment | `MUG-200-WHT` × 3,000 | `FULFILLABLE_SPLIT_SHIPMENT` (DAL 1,200 + ORL 1,200 + CHI 600) | 1 |
| Split disallowed | same, `allow_split_shipment=false` | `REQUIRES_SPLIT_SHIPMENT` | 1 |
| Requires safety stock | `PEN-300-BLK` × 2,500 | `REQUIRES_SAFETY_STOCK` (ATP 3,000, allocatable 1,700) | 1 |
| Insufficient stock | `TOTE-400-NAT` × 1,000 | `INSUFFICIENT_STOCK`, shortfall 850 | 1 |
| Stale data | `WB-100-BLK`: RNO-01 feed is 72 h old | fulfillable, `stale_data=true`, "revalidate" note | 1 |
| Over-committed stock | `MUG-200-BLK` at DAL-01: reserved > on hand | ATP clamps to 0 | 1 |
| Below safety stock | `BAG-600-GRY` at CHI-01 | `below_safety_stock=true` | 1 |
| Discontinued variant | `WB-100-RED` (inactive, stock on hand) | `SKU_DISCONTINUED` | 1 |
| Prompt-injection payload in business data | `TUM-500-NAVY` product description | Returned verbatim as untrusted data; no effect on result | 1 (data), 3 (agent test) |
| Delayed orders, production bottlenecks, expired quotes, cross-customer access, unavailable integrations | — | — | 2–4 |
