# Phase 6c review: CI/CD, Terraform for AWS, and scanning

Date: 2026-12-13.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions and a short time box.
- **What it checked and ran:**
  - the workflows, scripts, Makefile targets, scan configuration and Terraform;
  - `terraform validate`, the related unit tests, and `ruff`.
- It did not run actionlint or the scanners; the main agent ran them.
- **Human review:** not performed.

**Also found by running the scanners:**
- fixable OS and Python vulnerabilities in the `promoops` image (Debian 12 base, `msgpack`, `urllib3`, the base image's `setuptools`). Fixed by moving to Debian 13 (`trixie`) and upgrading the packages.
- a Trivy exception that did not match, because Trivy reports paths through the module chain.

| ID | Sev. | Finding | Resolution |
|---|---|---|---|
| R6c-01 | **High** | `scan-images` ran `docker compose build`, which fails without `.env`, as on a CI runner | Builds with `--env-file .env.example`: placeholders suffice, images hold no secrets |
| R6c-02 | **High** | Release pushed to GHCR while staging pulled from ECR, where nothing pushed | Staging pulls from GHCR (placeholder owner). The ECR repositories are kept for a later OIDC push. Documented |
| R6c-03 | Medium | Every merged promotion re-triggered a release and a new promotion PR | Release runs only after CI succeeds on main, skips promotion commits, and uses one standing `promote/staging` branch |
| R6c-04 | Medium | Release did not wait for CI or the image scan | `workflow_run` on CI success, building exactly the commit CI approved |
| R6c-05 | Medium | PRs opened with `GITHUB_TOKEN` do not trigger CI and need a repository setting | Documented in KNOWN_LIMITATIONS: use a GitHub App token for the promotion step |
| R6c-06 | Medium | Playwright browsers installed before `npm ci` could mismatch the locked version | `npm ci` first, then `npx --no-install playwright install` |
| R6c-07 | Medium | CI's config scan would not see the same Terraform module tree as local | The security job runs `make tf-validate` (init) before `scan-config` |
| R6c-08 | Low/Med | External Secrets could not read the Redis token secret | The role may read the app and Redis secrets |
| R6c-09 | Low | The KSV-0014 compensating test covered only the base values | It also checks every environment's overrides |
| R6c-10 | Low | Pod Identity trust without conditions; creator admin; private endpoint reachability | `aws:SourceAccount` condition; the other two documented in `aws.md` |
| R6c-11 | Low | ECR lifecycle could expire the promoted digest | Counts only `sha-` release images and keeps 200 |
| R6c-12 | Low | Claims ahead of evidence (this file, wording) | This file; limitation wording; gitleaks config comment |

## Checked and found sound by the reviewer
- **Workflow security:**
  - read-only token by default, widened per job;
  - every action pinned by full SHA;
  - `persist-credentials: false`;
  - no `pull_request_target`;
  - no attacker-controlled expressions in `run:`;
  - timeouts and concurrency groups on every job.
- **E2E workflow:** logs uploaded only on failure, never `.env`.
- **`pin_digests.py`:** strict.
- **Terraform:**
  - inputs match the EKS v21 and VPC v6 modules; lock file pins every platform;
  - subnets do not overlap;
  - security groups admit the data tier only from the node security group;
  - RDS: encrypted, private, deletion-protected, TLS-only, password managed by RDS;
  - Redis: TLS, auth token, `noeviction`;
  - S3: private, versioned, KMS, TLS-only;
  - Secrets Manager with KMS;
  - least-privilege IAM; IMDSv2 hop 1; NetworkPolicy enforcement in the VPC CNI.
- **Honesty:** consistent "validated, never planned or applied; never run on GitHub" wording.
