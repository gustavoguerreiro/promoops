# Feature 2d — Object storage (S3-compatible) for artwork and product documents

Status: **Locally verified, Independently reviewed** (2026-12-10; see `docs/reviews/phase-2d-review.md`). Phase 2, slice d. Related: spec 2c (catalog-mcp), threat model I4, **ADR-0008** (SeaweedFS replaces MinIO locally: MinIO's community images are no longer published).

## 1. Problem statement
Sales and support staff need product spec sheets, decoration templates and approved artwork proofs. These files live in object storage (Amazon S3 in the cloud, SeaweedFS locally; ADR-0008). An agent must be able to hand a user a link to the right file **without** gaining the ability to list, read or write arbitrary objects.

## 2. Functional requirements
| ID | Requirement |
|---|---|
| FR-2d-1 | SeaweedFS (S3 gateway) runs in compose; a private bucket `promoops-assets` holds synthetic files (spec sheet PDFs, decoration templates, sample artwork) |
| FR-2d-2 | The app DB gets a `product_assets` table: `id` (UUID), `product_code`, `asset_type` (enum `SPEC_SHEET`, `DECORATION_TEMPLATE`, `SAMPLE_ARTWORK`), `object_key` (server-generated), `content_type`, `size_bytes`, `sha256`, `created_at`. **Object keys never come from callers** |
| FR-2d-3 | catalog-mcp adds `list_product_assets(product_code)` and `get_product_asset_link(asset_id)`. The second returns a **presigned GET URL** valid for ≤ 5 minutes, plus content type, size and checksum |
| FR-2d-4 | The S3 adapter uses boto3 with an endpoint override. The application's identity has `Read:promoops-assets` only: no List, Put or Delete. Seeding uses a separate admin identity |

## 3. Security
- Asset IDs are UUIDs resolved through the DB. Path traversal, wildcards and other buckets are unreachable by construction.
- The presign TTL is capped server-side (300 s) and is not taken from the caller. Response headers are forced (`ResponseContentDisposition=attachment`, a fixed content type), so a stored HTML file cannot be rendered inline.
- The bucket is private, with no public policy. Seeded objects are uploaded by a one-shot setup job with separate admin credentials.
- Presigned URLs are bearer capabilities: they are logged only by asset ID, never in full.
- Only the S3 gateway listens on the network; the store's unauthenticated internals (master, volume, filer) bind to loopback (review R2d-01).
- Integrity: before signing, the HEAD size, **ETag (MD5)** and content type must equal the registered values (review R2d-02).
- Host consistency: URLs are signed for the public endpoint (`http://localhost:8333`), and HEAD checks use the internal one (`http://object-storage:8333`). Signatures cover the Host header, so a mismatch would break them.

## 4. Acceptance criteria
| ID | Criterion |
|---|---|
| AC2d-01 | A presigned URL downloads the exact object (sha256 matches) and stops working after expiry |
| AC2d-02 | Unknown or malformed asset IDs are rejected, and no tool argument reaches S3 as a key. Assets are catalog-public within `catalog:read`, so there is no per-product ownership check; customer-specific artwork (Phase 4) will need one (review R2d-09) |
| AC2d-03 | The application credentials cannot list the bucket, put or delete objects, or read other buckets (verified against SeaweedFS with the real identity configuration) |
| AC2d-04 | Compose, demo and E2E are updated |

## 5. Trade-offs
- boto3 is synchronous: HEAD calls run in a worker thread (`asyncio.to_thread`), and presigning is local computation with no network call. An async S3 client (aioboto3) would add a dependency for little gain at this call volume.
- Before signing, a HEAD verifies that the object exists and that its size matches the registered size; a mismatch is reported as `ASSET_INTEGRITY_ERROR`, never as a link to an unexpected object.
