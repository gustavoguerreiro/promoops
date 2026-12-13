# Feature 6c — CI/CD (GitHub Actions), AWS with Terraform, and scanning

Status: **Specified** (2026-12-13). Phase 6, third slice. Scope: master prompt §23 (cloud and Terraform) and the CI half of §24, completing §33 Phase 6 ("CI/CD workflows", "Terraform AWS deployment definitions"). Related: specs 6a, 6b.

## 1. Problem statement
Every check runs locally through `make`. Nothing enforces them on a pull request, images are not built or published by a pipeline, and the AWS deployment exists only as staging Helm values. This slice adds the pipeline and the infrastructure definitions. It runs none of it against GitHub or AWS: pushing, publishing and `terraform apply` need explicit human approval (CLAUDE.md).

## 2. Functional requirements
| ID | Requirement |
|---|---|
| FR-6c-1 | **CI workflow** (`.github/workflows/ci.yml`, on pull requests and pushes to main). Jobs: <br>• lint, format and type checks; <br>• unit, integration and contract tests (Testcontainers on the runner); <br>• frontend type check, lint and build; <br>• Helm validation (`make k8s-validate`); <br>• Terraform `fmt -check`, `init -backend=false` and `validate`; <br>• dependency vulnerability scanning (Python and npm); <br>• secret scanning (gitleaks); <br>• IaC and Dockerfile misconfiguration scanning; <br>• container builds with an image vulnerability scan. <br>Every job calls the same `make` targets used locally |
| FR-6c-2 | **E2E workflow** (`e2e.yml`, on pushes to main and on demand): bootstrap generated secrets, Compose stack, seed, backend E2E and the Playwright suite. Logs are uploaded on failure, never `.env` |
| FR-6c-3 | **Release workflow** (`release.yml`, on pushes to main): build the images, push them to GHCR tagged `sha-<commit>`, and open a pull request that pins the new **digests** in the environment values. That pull request is the GitOps promotion. Argo CD deploys after it is reviewed and merged |
| FR-6c-4 | **Workflow hardening:** <br>• `permissions: contents: read` by default, widened per job only where needed; <br>• third-party actions pinned by full commit SHA; <br>• no secrets on `pull_request` from forks (no `pull_request_target`); <br>• concurrency groups; <br>• dependency caching (uv, npm); <br>• timeouts on every job. <br>`actionlint` validates the workflows (`make ci-lint`) |
| FR-6c-5 | **Terraform** (`infrastructure/terraform/`): modules for the network (VPC across 3 AZs: public, private-app and private-data subnets; NAT; VPC endpoints), EKS (private API endpoint option, managed node group, KMS envelope encryption of Secrets, Pod Identity), ECR (immutable tags, scan on push), RDS PostgreSQL, ElastiCache Redis (TLS, auth), S3 (assets: private, versioned, encrypted), Secrets Manager, and least-privilege IAM roles per workload (External Secrets, catalog-mcp read-only S3). A `staging` environment composes them. Remote state: an S3 backend with locking, declared but not initialized |
| FR-6c-6 | **Validation only:** `make tf-validate` runs `terraform fmt -check -recursive`, then `init -backend=false` and `validate` per environment. No AWS credentials are used, no plan against AWS, never `apply` |
| FR-6c-7 | **Scanning** (`make scan`): <br>• gitleaks over the Git history; <br>• pip-audit on the locked Python dependencies; <br>• `npm audit` (high and above); <br>• Trivy config on Dockerfiles, Compose, the Helm chart and Terraform; <br>• Trivy image on the built images (fixed HIGH/CRITICAL). <br>Findings are fixed or listed with a reason in `docs/security/scan-exceptions.md` |
| FR-6c-8 | **Docs:** `docs/infrastructure/aws.md` covers networking, public/private boundaries, security groups, database and object-storage access, workload identity, secret injection, environment separation, state management, backup and recovery, and cost drivers. It also states the line between what is defined, what is validated locally, and what was never deployed |

## 3. Honesty rules for this slice
- The workflows have **not run on GitHub** until the repository is pushed (that needs Gustavo's approval). Locally they are validated with actionlint, and their `make` targets were run.
- Terraform is **validated, not planned or applied**. No statement may imply an AWS deployment.
- Cost: drivers and how to estimate them (AWS Pricing Calculator); no invented figures.

## 4. Acceptance criteria
| ID | Criterion |
|---|---|
| AC6c-01 | `make ci-lint` (actionlint) passes on every workflow |
| AC6c-02 | `make tf-validate` passes for every Terraform environment and module |
| AC6c-03 | `make scan` runs every scanner; each finding is fixed or documented |
| AC6c-04 | Each `make` target that CI calls succeeds locally |
