# Phase 2d review: object storage (product assets), catalog-mcp asset tools

Date: 2026-12-10.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It used its own throwaway SeaweedFS container and identities, and probed the live stack without credentials. It did not write this code.
- The main agent verified the findings before fixing them. R2d-01 was reproduced on the live stack: the `catalog-sim` container read a spec-sheet PDF straight from the filer on port 8888, with no credentials.
- Human review: not performed.

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R2d-01 | **High** | `weed server` also runs a master, volume server and filer. They accept unauthenticated requests and listened on the compose network, so any container could read, list, overwrite or delete objects and bypass the S3 identities | **Reproduced** | Internals bind to loopback (`-ip=127.0.0.1 -ip.bind=127.0.0.1`); only the S3 gateway listens (`-s3.ip.bind=0.0.0.0`). Object storage moved to a dedicated `storage` network shared only with catalog-mcp and storage-seed. Validated in a spike first (8888/9333/8080 blocked, S3 OK) | E2E `test_storage_internals_unreachable_even_from_the_storage_network[3]`, plus the positive control `test_s3_gateway_reachable_from_the_storage_network` |
| R2d-02 | Medium | The integrity check compared size only, so a same-size swap still got a signed link | Confirmed | `etag_md5` registered (uploads carry `ContentMD5`); ETag **and** content type are compared with HEAD before signing | `test_same_size_swap_or_retyped_object_is_never_linked[2]`. Mutation check: removing the comparisons fails both |
| R2d-03 | Medium | botocore logs canonical requests and signatures at DEBUG, enough to rebuild presigned URLs (repeat of R2a-01) | Confirmed | `botocore`, `boto3`, `urllib3`, `s3transfer` pinned to WARNING | `test_presign_signature_never_reaches_debug_logs` |
| R2d-04 | Medium | New services were not hardened (SeaweedFS ran as root, no `cap_drop`/`read_only`) | Confirmed | Object storage runs as the image's `seaweed` user (uid 1000) with `read_only`, `cap_drop: ALL`, `no-new-privileges` and tmpfs `/tmp`; storage-seed is hardened the same way. The first attempt (cap_drop while root) failed to start: root without `DAC_OVERRIDE` cannot write the uid-1000 data dir. Running as the owning user was the right fix | `make up` (uid 1000 verified with `id`) |
| R2d-05 | Low | The compose least-privilege E2E test asserted only "some ClientError", and the test fixture used a copy of the identity config | Confirmed | Positive HEAD control plus exact `AccessDenied` codes. Compose and tests now render the **same** template file (`infrastructure/object-storage/s3-identities.json.tmpl`) with the same flags | `test_storage_app_identity_is_read_only_in_compose` |
| R2d-06 | Low | Storage error mapping and asset audit outcomes were untested | Confirmed | Unit tests with a failing client; contract test of audit outcomes (and that audit rows never hold a URL) | `test_head_error_mapping[4]`, `test_head_404_is_none`, `test_asset_audit_outcomes[2]` |
| R2d-07 | Low | `ListMultipartUploads` is allowed for the app identity; the documented `ListBuckets` caveat was wrong (it returns no names) | Confirmed | ADR-0008 and KNOWN_LIMITATIONS corrected | `test_list_buckets_reveals_no_names_to_the_app_identity` |
| R2d-08 | Low | botocore honours environment proxies; downloads used `trust_env=True` (repeat of 2b I-5) | Confirmed | `Config(proxies={})` on the storage clients. Demo and test downloads are local only; documented | — |
| R2d-09 | Low | Spec AC2d-02 claimed "other products' assets are rejected", but asset access is uniformly governed by `catalog:read` | Confirmed | Spec corrected: assets are catalog-public within the scope. A per-product check would add no protection today; customer-specific artwork (Phase 4) will need ownership checks | — |
| R2d-10 | Low | Status docs were stale | Confirmed | Updated **after** this file, the fixes and verification existed (lesson D-15) | — |
| R2d-11 | Info | `created_at` was overwritten on reseed; `ConnectionClosedError` was mapped to `STORAGE_ERROR`; a near-vacuous unit assertion | Fixed | `created_at` is kept on upsert; closed connections map to `STORAGE_UNAVAILABLE`; the assertion was removed | `test_head_error_mapping` |
| R2d-11 | Info | No content-type allowlist CHECK; stale rows after registry removals; storage timeout not in the budget validator (worst case about 9 s, under 12 s) | Accepted and documented | — | — |
| R2d-12 | Info | The compose `printf` rendering does not leak secrets via process arguments; `docker inspect` shows env as for all services | Accepted | — | — |

## Post-fix verification (2026-12-10)
- `make lint` and `make typecheck`: clean (73 files).
- `make test`: **461 passed** (coverage 85%).
- `make clean && make up && make seed`: fresh install with all 12 services healthy; object storage runs as uid 1000.
- `make test-e2e`: **21 passed**.
- `make demo`: complete, including a verified asset download.
