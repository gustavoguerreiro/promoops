# Data Model

Status:
- Phase 1 tables: **Specified and implemented** (`database/migrations`).
- All other entities: **Planned**.

## Conventions

- PostgreSQL 17. Schema `public` holds the modern application model. Schema `legacy_erp` (Phase 2) holds the fictional legacy ERP; only the ERP simulator reads it.
- Surrogate keys: `BIGINT GENERATED ALWAYS AS IDENTITY` for internal rows, `UUID` for externally referenced or audit rows. Natural keys (SKU, warehouse code) get `UNIQUE` constraints.
- Timestamps: `TIMESTAMPTZ`, stored and compared in UTC.
- Money (Phase 2+): `NUMERIC(12,4)` for unit prices, `NUMERIC(14,2)` for totals, plus a `CHAR(3)` ISO-4217 currency column. Python `Decimal` only. Never `float`.
- Quantities: `INTEGER` with `CHECK (>= 0)`.
- All SQL goes through SQLAlchemy Core/ORM with bound parameters. No string-built SQL.

## Phase 1 ER diagram

```mermaid
erDiagram
    products ||--o{ product_variants : has
    product_variants ||--o{ inventory_levels : stocked_as
    warehouses ||--o{ inventory_levels : holds
    products {
        bigint id PK
        varchar product_code UK
        varchar name
        text description
        varchar category
        bool is_active
    }
    product_variants {
        bigint id PK
        bigint product_id FK
        varchar sku UK
        varchar color
        varchar size
        bool is_active
    }
    warehouses {
        bigint id PK
        varchar code UK
        varchar name
        varchar city
        varchar state
        varchar time_zone
        bool is_active
    }
    inventory_levels {
        bigint id PK
        bigint variant_id FK
        bigint warehouse_id FK
        int quantity_on_hand
        int quantity_reserved
        int safety_stock
        timestamptz last_updated_at
    }
    tool_invocations {
        uuid id PK
        timestamptz occurred_at
        varchar server_name
        varchar tool_name
        varchar subject
        varchar client_id
        varchar outcome
        varchar error_code
        int duration_ms
        varchar correlation_id
        jsonb arguments
    }
```

## Data dictionary (Phase 1)

### `products`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | bigint identity | PK | |
| product_code | varchar(32) | UNIQUE, NOT NULL | e.g. `WB-100` |
| name | varchar(200) | NOT NULL | |
| description | text | NOT NULL, default '' | **Untrusted text.** May contain injection payloads (seeded on purpose) |
| category | varchar(64) | NOT NULL | |
| is_active | boolean | NOT NULL, default true | |

### `product_variants`
| Column | Type | Constraints |
|---|---|---|
| id | bigint identity | PK |
| product_id | bigint | FK → products.id, NOT NULL, indexed |
| sku | varchar(64) | UNIQUE, NOT NULL, `CHECK (sku = upper(sku))` |
| color | varchar(64) | nullable |
| size | varchar(32) | nullable |
| is_active | boolean | NOT NULL, default true |

### `warehouses`
| Column | Type | Constraints |
|---|---|---|
| id | bigint identity | PK |
| code | varchar(16) | UNIQUE, NOT NULL, `CHECK (code ~ '^[A-Z]{3}-[0-9]{2}$')` |
| name | varchar(120) | NOT NULL |
| city | varchar(80) | NOT NULL |
| state | varchar(2) | NOT NULL |
| postal_code | varchar(5) | NOT NULL, `CHECK (postal_code ~ '^[0-9]{5}$')` (migration 0003); the shipping origin for freight quotes |
| time_zone | varchar(64) | NOT NULL (IANA name) |
| is_active | boolean | NOT NULL, default true |

### `inventory_levels`
| Column | Type | Constraints |
|---|---|---|
| id | bigint identity | PK |
| variant_id | bigint | FK → product_variants.id, NOT NULL |
| warehouse_id | bigint | FK → warehouses.id, NOT NULL |
| quantity_on_hand | int | NOT NULL, `>= 0` |
| quantity_reserved | int | NOT NULL, `>= 0` |
| safety_stock | int | NOT NULL, `>= 0` |
| last_updated_at | timestamptz | NOT NULL |
| | | `UNIQUE (variant_id, warehouse_id)`. This unique index also serves the per-variant lookup |

Reserved may exceed on-hand: over-commitment happens in real operations. The domain clamps ATP at 0 instead of rejecting the row.

### `tool_invocations`
Append-only by convention. It is not tamper-proof: an ordinary table can be modified by a DB superuser (see `docs/security/threat-model.md`).

| Column | Type | Notes |
|---|---|---|
| id | uuid | PK |
| occurred_at | timestamptz | indexed |
| server_name, tool_name | varchar(64) | |
| subject, client_id | varchar(255) | From the verified token, never from arguments |
| outcome | varchar(16) | `CHECK IN ('success','tool_error','forbidden','internal_error')` |
| error_code | varchar(64) | nullable |
| duration_ms | int | |
| correlation_id | varchar(64) | |
| arguments | jsonb | Sanitized: only schema-declared fields, strings truncated |

### `product_assets` (migration 0004, spec 2d)
| Column | Type | Notes |
|---|---|---|
| id | uuid | PK; uuid5 of the object key (deterministic seed) |
| product_code | varchar(32) | indexed |
| asset_type | varchar(32) | `CHECK IN ('SPEC_SHEET','DECORATION_TEMPLATE','SAMPLE_ARTWORK')` |
| object_key | varchar(512) | UNIQUE; `CHECK` shape `products/<CODE>/<type>/<file>`; server-generated, never from callers |
| filename, content_type | varchar | Used for forced download headers |
| size_bytes | bigint | `> 0`; compared with a HEAD before any link is signed |
| sha256 | char(64) hex | returned so clients can verify downloads |
| created_at | timestamptz | |

## Planned entities by phase

| Phase | Entities |
|---|---|
| 2 | `legacy_erp.*` (fictional legacy schema with legacy naming such as `ORDHDR`, `ORDLIN`, `ITMMST`, fixed-width codes and `CHAR` dates), carriers, shipments, shipment_events, decoration methods, price tiers, setup fees |
| 3 | agent_sessions, llm_usage_records, quotes, quote_lines |
| 4 | customers, customer_accounts, customer_pricing_agreements, purchase_order_drafts, approval_requests (payload digest, amount, currency, expiry, status), po_executions (idempotency key UNIQUE, status incl. `EXECUTION_UNCERTAIN`), outbox_events, audit_events |
| 5 | operational_alerts, background_job_executions, integration_health |

## Seed data

`promoops.db.seed` is deterministic and idempotent (upsert by natural key). It contains 5 warehouses, 6 products and 10 variants, covering the scenarios in [`../docs/research/business-domain.md`](../docs/research/business-domain.md). Timestamps are computed relative to seed time so that "fresh" and "stale" stay meaningful.
