# AWS deployment path (spec 6c)

**Status: defined and validated locally, never deployed.**
- `terraform fmt`, `init -backend=false` and `validate` pass, through `make tf-validate`.
- No plan was made against an AWS account, nothing was applied, and no AWS credentials were used.
- The Helm staging values (`infrastructure/helm/promoops/values-staging.yaml`) render and pass kubeconform, but they have never run on EKS.

| Layer | Definition | Validated locally | Deployed |
|---|---|---|---|
| Terraform (VPC, EKS, RDS, ElastiCache, S3, ECR, Secrets Manager, IAM) | `infrastructure/terraform/` | yes (`make tf-validate`) | no |
| Workloads on EKS | Helm chart + `values-staging.yaml` | yes (`make k8s-validate`) | no (Kind only, with `values-kind.yaml`) |
| CI/CD | `.github/workflows/` | yes (`make ci-lint`, and every `make` target CI calls) | no GitHub run yet: the repository has not been pushed |

## Networking and boundaries
- **One VPC** (`10.20.0.0/16`) across three AZs, in three tiers:
  - public `/22` subnets, for load balancers only;
  - private `/19` application subnets, for EKS nodes and pods;
  - private `/24` data subnets, for RDS and ElastiCache, with no route to the internet.
- **Egress:** NAT (one shared in staging, one per AZ in production). VPC endpoints for S3 (gateway), ECR, STS, Secrets Manager, CloudWatch Logs and EKS Auth (interface), so AWS API traffic stays inside the VPC.
- **Public entry:** the EKS API endpoint is **private**. The only public entry is the ingress controller's load balancer (TLS), which serves the dashboard, the API and the identity provider (`ingress` in the staging values).
- **Flow logs:** VPC flow logs go to CloudWatch, kept 90 days.
- **Cluster access:** the API endpoint has no public address, so operators, CI and Argo CD (`staging-eks`) reach it from inside the VPC (VPN, bastion or in-VPC runners). The applier's admin access comes from the module's creator option; production should use explicit access entries.
- **Images:** release publishes to GHCR and staging pulls from there. The ECR repositories are defined for a later OIDC-authenticated push.

## Security groups and data access
- **PostgreSQL (RDS 17):** `5432` only from the EKS node security group.
  - Encrypted, private, Multi-AZ in production, and `rds.force_ssl=1`.
  - The master password is created and rotated by RDS in Secrets Manager (`manage_master_user_password`), so it never enters Terraform state.
  - IAM database authentication is enabled for future per-service users.
- **Redis (ElastiCache):** `6379` only from the nodes.
  - TLS in transit, encryption at rest, an auth token, two nodes with automatic failover.
  - `noeviction`, because it is the broker and the lock store (spec 5).
- **Pod-level control:** the VPC CNI enforces the chart's NetworkPolicies, so every pod's egress is limited to its listed flows plus the VPC CIDR on 5432, 6379 and 443 (`egressExternal` in the staging values).

## Object storage
- **The assets bucket:**
  - private: all public access blocked, BucketOwnerEnforced;
  - versioned, with non-current versions expiring after 90 days;
  - SSE-KMS with a dedicated key and rotation;
  - TLS only, through a bucket policy that denies insecure transport.
- **Access:** catalog-mcp reads it (GetObject and presigned links); nothing in the platform can list, write or delete. This mirrors the local read-only identity (ADR-0008).

## Workload identity and secrets
- **EKS Pod Identity:** each AWS permission belongs to one namespace/ServiceAccount pair.
  - `external-secrets` may read only `promoops/staging/*` (plus `kms:Decrypt` on its key).
  - `catalog-mcp` may only `s3:GetObject` the assets bucket.
  - Nodes enforce IMDSv2 with hop limit 1, so pods cannot borrow the node role.
- **Secret injection:** values are written to Secrets Manager out of band, by an operator and never through Terraform. External Secrets syncs them into the `promoops-secrets` Kubernetes Secret, the one the chart references.
  - Kubernetes Secrets are envelope-encrypted with a KMS key (EKS `encryption_config`).
  - The Redis auth token is the only generated secret in Terraform state (see State).

## Environment separation
- One Terraform root per environment (`environments/staging`; production would be a sibling with its own state and account), sharing the modules.
- Separate AWS accounts per environment are recommended (AWS Organizations), with one CI deploy role per account.
- Argo CD registers each cluster under its own name (`staging-eks`). Promotion is a reviewed pull request that pins digests (`release.yml`).

## State management
- **Backend:** S3, with native locking (`use_lockfile`), versioning and KMS encryption, configured at `init` time from an untracked `backend.hcl` (`backend.hcl.example`).
- **Access:** state holds the Redis auth token and resource identifiers, so only the deploy role may read it.
- **Provider pins:** `.terraform.lock.hcl` pins the provider checksums for Linux, Windows and macOS.

## Backup and recovery (assumptions)
- **RDS:** automated backups with point-in-time recovery (7 days in staging), a final snapshot on deletion, and deletion protection. RPO is about 5 minutes (PITR). RTO is a restore to a new instance, then a Secret update.
- **ElastiCache:** one daily snapshot. Its contents can be rebuilt: queued jobs are re-scheduled by beat, locks expire, and the cache refills.
- **S3:** versioning recovers overwritten or deleted assets for 90 days.
- **Cluster:** stateless. It is rebuilt from Terraform, then Argo CD re-syncs from Git.
- **Not done:** restore drills have not been run.

## Cost drivers (no figures: estimate with the AWS Pricing Calculator)
- **Always-on:**
  - the EKS control plane (per cluster-hour);
  - the managed nodes (instance type × count; 2× `m7i.large` in staging);
  - NAT gateways (per hour plus per GB; one in staging);
  - interface VPC endpoints (per endpoint-hour per AZ: 6 endpoints × 3 AZs);
  - RDS (`db.t4g.medium`, plus Multi-AZ in production);
  - ElastiCache (2 × `cache.t4g.small`);
  - the load balancer.
- **Usage:** data transfer, CloudWatch Logs ingestion (flow logs, control-plane logs), S3 storage and requests, ECR storage, KMS requests, and LLM tokens (when the Anthropic provider is used; reported on the LLM usage page).
- **Main levers:**
  - interface endpoints versus NAT data processing;
  - node instance types and count;
  - Multi-AZ only where needed;
  - log retention.
