# Phase 6b review: Kubernetes (Helm, Kind) and GitOps (Argo CD)

Date: 2026-12-13.

**How the review ran:**
- One **separate reviewer subagent**, starting from a fresh context with read-only instructions. It did not write this code.
- **What it checked:** the chart, values, scripts and tests, plus the running Kind cluster through read-only `kubectl get/describe/top/events`. It found the worker OOM in the live cluster.
- **What it ran:** `helm lint`, `helm template`, the chart unit tests, `ruff`, `mypy`.
- The main agent verified each finding before fixing it, and re-ran everything on the cluster through Argo CD. **Human review:** not performed.

**Before the review**, development itself had found and fixed two ordering failures:
- the migration as a post-install hook deadlocked with the pods' `wait-for-schema` (D-29);
- missing sync waves left the databases without ServiceAccounts under Argo CD (D-30).

A host suspend also broke the control plane's credentials; restarting the node fixed it (documented).

| ID | Sev. | Finding | Verified | Resolution | Regression test |
|---|---|---|---|---|---|
| R6b-01 | **High** | The NodePort ingress rule had no `from`: any pod in any namespace could reach the MCP servers, API, Keycloak and object store; the smoke tests only proved egress denials | Read; then proven fixed from another namespace | MCP servers no longer published (port-forward for tests). Published Services use `externalTrafficPolicy: Local`, and the rule admits only `ipBlock` 0.0.0.0/0 except the pod CIDR (pinned in the Kind config) | `test_pods_outside_the_release_cannot_get_in` |
| R6b-02 | **High** | The worker was OOM-killed: its `celery inspect ping` liveness probe started a second interpreter in the pod's memory | Observed in the cluster | Liveness/readiness/startup on the worker's own `/metrics` port; limit raised to 768Mi | Smoke: every Deployment available |
| R6b-03 | **High** (staging) | The hook-mode migration depended on a ServiceAccount and ConfigMap created after hooks, and its NetworkPolicy had no route to RDS | Read | Hook pod uses no chart ServiceAccount and inline environment; jobs accept `egressExternal`, set for staging | Render inspection |
| R6b-04 | Medium | The migrate Job name hashed only the image; other spec changes would hit the immutable-field error | Read | Name hashed over the whole rendered pod template | — |
| R6b-05 | Medium | Rollback across a migration crash-loops the init container; no unit tests for `wait_for_schema` | Read | Decision function with an explicit `--allow-newer` (expand/contract only, off by default); documented | `test_wait_for_schema.py` |
| R6b-06 | Medium | NetworkPolicy denials could pass for the wrong reason (any non-zero exit) | Read | Denials must be timeouts, with a positive control from the same pod; plus the cross-namespace ingress test | Smoke tests |
| R6b-07 | Medium | Integration check could pass on stale rows; the seed Job's TTL broke the smoke test after an hour | Read | Only checks from the last 90 s count; seed TTL removed | Smoke tests |
| R6b-08 | Medium | GitOps claims vs the script: "committed history" (it is a working-tree snapshot), "handover" (it is a reinstall), `deploy` fighting Argo CD | Read | Wording corrected (spec, Makefile, docstring); `deploy` refuses when Argo CD owns the release; `gitops` waits for the mirror's HEAD | — |
| R6b-09 | Medium | Staging values: open HTTPS egress, no route to the collector, localhost defaults for CORS/agent token/audiences, an auth Ingress rule to a disabled Keycloak | Read | VPC-only HTTPS, collector namespace egress, staging hosts and audiences, conditional auth rule; simulators noted | kubeconform |
| R6b-10 | Medium/Low | Mutable third-party tags, unpinned node image, manifests applied unverified, unpinned daemon image | Read | Digests for every third-party image and the node; SHA-256 check before applying the metrics-server and Argo CD manifests; daemon base image by digest (the package install is documented) | `test_kind_values_pin_every_image_by_digest` |
| R6b-11 | Low/Med | Pod Security Admission not enforced | Read | `restricted` enforced (namespace label via the script and Argo CD managed metadata) | `test_pods_run_restricted` (now also init containers and seccomp) |
| R6b-12 | Low | AppProject allowed any namespaced kind; staging app pointed at the local cluster | Read | Namespaced-kind whitelist; staging destination is a named cluster not registered locally | kubeconform (CRD schemas) |
| R6b-13 | Low | Client-side apply kept a copy of the Secret in an annotation; DSN passwords not URL-quoted; `.env` quotes | Read (annotation keys only) | Server-side apply; `quote()`; quote/`export` handling | `test_kind_env.py` |
| R6b-14 | Low | A failed digest rewrite was silent | Read | `re.subn` with an exact count, or exit | — |
| R6b-15 | Low | PVCs deleted with the Application | Read | `Delete=false` beside `Prune=false` | — |
| R6b-16 | Low | beat allowed into PostgreSQL; scraper rule without the instance; worker not scrapeable | Read | Fixed all three | Render inspection |
| R6b-17 | Low | beat could overlap during a rollout; probe coverage | Read | `Recreate` for beat; beat's lack of probes justified in values (it serves nothing) | — |
| R6b-18 | Low | Spec/code drift (hooks, Secret command, values paths, versions, CRDs, metrics-server) | Read | Spec corrected; the Argo CD manifests are now validated against CRD schemas; the API HPA uses metrics-server on Kind | — |

## Checked and found sound by the reviewer
- **NetworkPolicies:** default deny in both directions with pairwise-consistent allow-lists; the DNS rule is correct; policies are applied early.
- **Pods and Secrets:**
  - restricted security contexts everywhere (Keycloak's writable root filesystem is the one justified exception);
  - no service-account tokens, RBAC objects or service links;
  - no secret values in the chart;
  - the E2E test client is present only in the Kind render.
- **Rendering and sync:**
  - the image helper prefers digests;
  - Kind env overrides deep-merge as intended;
  - sync waves and Job naming are sound;
  - PVCs are kept and never pruned;
  - HPA and PDB are used only where meaningful.
- **Local environment:**
  - the registry and all host ports bind to 127.0.0.1;
  - the Git daemon is not published and is read-only;
  - `down()` cleans up;
  - subprocess calls never use a shell;
  - Argo CD is pinned and the release name is stable.
