# ADR-0008: SeaweedFS as the local S3-compatible store (instead of MinIO)

- Status: Accepted (2026-12-10). **Awaiting human confirmation.**
- **Context:**
  - Spec 2d needs a local S3-compatible service with: presigned GET URLs with forced response headers and enforced expiry; a credential that can read objects in one bucket but cannot list, write or delete; Apache-2.0 or similar licensing; images that are actively maintained.
  - The brief suggested MinIO "or an equivalent". On 2026-12-10, `docker pull minio/minio` failed ("repository does not exist") and `quay.io/minio/minio` returned 401. MinIO's community distribution is no longer available as a public image.

## Options evaluated (pulled and inspected 2026-12-10)
| Option | Image built | Fit |
|---|---|---|
| SeaweedFS (`chrislusf/seaweedfs:4.57`, Apache-2.0) | 2026-12-07 | S3 gateway with per-action, per-bucket identities (`Read:bucket` without `List`). **Verified by a spike** (below) |
| RustFS (`rustfs/rustfs`) | 2026-11-26 | MinIO-compatible IAM; young project |
| Garage (`dxflrs/garage:v2.1.0`) | 2025-09-15 | Bucket permissions are coarse (read access includes listing) |

**Spike result** (throwaway script, SeaweedFS 4.57):
- The read-only identity: HEAD/GET allowed; ListObjects, PutObject and DeleteObject denied; GET on another bucket denied.
- Presigned GET with `ResponseContentDisposition` and `ResponseContentType` → 200 with the forced headers.
- Tampered key → 403. After expiry → 403.
- **Caveats (corrected by review R2d-07):** `ListBuckets` succeeds for the restricted identity but returns **no** bucket names. `ListMultipartUploads` on the asset bucket is allowed, which would reveal the keys of in-progress uploads. None exist in normal operation.
- **Network exposure (review R2d-01):** `weed server` also runs a master, volume server and filer that accept **unauthenticated** requests. They are bound to loopback (`-ip=127.0.0.1 -ip.bind=127.0.0.1`); only the S3 gateway listens on the network (`-s3.ip.bind=0.0.0.0`), and the service sits on a dedicated `storage` network.

## Decision
- Use SeaweedFS 4.57 (pinned) locally, behind the standard S3 API through boto3, so the same adapter works against Amazon S3 in the cloud path (Phase 6).
- The application identity is configured with `Read:promoops-assets` only. Uploads happen in a one-shot seeding job with a separate admin identity.

## Consequences
- The application depends only on the S3 API. Changing the local store is a compose change, not a code change.
- SeaweedFS identities are configured from a JSON file rendered at container start from generated secrets and one shared template (`infrastructure/object-storage/s3-identities.json.tmpl`), which the tests also use. No secret is committed.
- The container runs as the image's `seaweed` user (uid 1000), with all capabilities dropped and a read-only root filesystem.
