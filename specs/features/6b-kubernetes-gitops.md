# Feature 6b — Kubernetes (Helm, Kind) and GitOps (Argo CD)

Status: **Locally verified** (2026-12-12; independent review: `docs/reviews/phase-6b-review.md`). Phase 6, second slice. Scope: master prompt §22 (Kubernetes) and the GitOps half of §24, as listed in §33 Phase 6 ("Kind cluster configuration", "Kubernetes manifests", "Helm charts", "Argo CD configuration", "smoke tests"). CI workflows and Terraform are 6c. Related: spec 6a, `specs/DEPLOYMENT.md`, ADR-0003.

## 1. Problem statement
The platform runs only under Docker Compose. The job asks for Kubernetes delivery through CI/CD and GitOps. This slice packages the platform as one Helm chart and deploys it to a local Kind cluster. It is reconciled by Argo CD from a Git repository, and proven by smoke tests, not just generated YAML.

## 2. Functional requirements
| ID | Requirement |
|---|---|
| FR-6b-1 | **Helm chart** `infrastructure/helm/promoops`. Every component is a values entry: the four MCP servers, the API, the worker, beat, the dashboard, and the local dependencies (two PostgreSQL databases, Keycloak, Redis, the object store, and the ERP, carrier and catalog simulators). Each component renders a Deployment, a Service, a ServiceAccount (no token automount) and its ConfigMap/Secret references. Optional per component: HPA, PodDisruptionBudget, PVC, NodePort |
| FR-6b-2 | **Hardened pods:** `runAsNonRoot`, explicit UID, `readOnlyRootFilesystem` with emptyDir for writable paths, `allowPrivilegeEscalation: false`, all capabilities dropped, `seccompProfile: RuntimeDefault`. Requests and limits on every container. Liveness, readiness and (for slow starters) startup probes. Where a component cannot meet a rule (Keycloak and PostgreSQL write to their own paths), the exception is in values and the chart README |
| FR-6b-3 | **NetworkPolicies:** default deny, ingress and egress, for every pod in the release. Allow rules list exactly the flows from the architecture: API → MCP servers and Keycloak; MCP servers → their upstreams and the database; catalog-mcp and the worker → object storage; scraping of :9464 by pods labelled `promoops.io/metrics-scraper` in the release; for the published NodePorts (dashboard, API, Keycloak, object store on Kind), only sources outside the pod network (`externalTrafficPolicy: Local`, `ipBlock` excluding the pod CIDR). The MCP servers are not published. Pod Security Admission `restricted` is enforced on the namespace. Egress is deny-by-default except DNS and listed flows |
| FR-6b-4 | **Migrations and seeds:** one migrator, `alembic upgrade head`, in two modes. <br>• **External database (staging/AWS):** a Helm `pre-install,pre-upgrade` hook and the Argo CD `PreSync` hook. <br>• **In-cluster database (Kind):** a regular Job applied after the database (sync wave 0 vs -1), named by the image digest, because Jobs are immutable. A post-install hook would deadlock: Helm runs it only after `--wait` sees Ready pods, and the pods wait for the schema. <br>Application pods wait for the Alembic head in an init container (`promoops.db.wait_for_schema`). Seeds (app DB, ERP, object store) run as a `post-install`/`PostSync` Job, enabled in local values only. Every resource of a component carries the component's sync wave; config and NetworkPolicies come first (-2) |
| FR-6b-5 | **Secrets:** the chart never contains secret values. It references a Kubernetes Secret (`promoops-secrets`) that `kind_env.py secrets` (part of `make k8s-up`) builds from the generated `.env` and applies server-side from memory. In AWS (6c) the same Secret comes from External Secrets |
| FR-6b-6 | **Kind:** a cluster config with one node and host port mappings on 127.0.0.1. Ports differ from Compose (dashboard 15180, API 18000, Keycloak 18180), so both can be installed (not run at once on 8 GB). There is a local registry; images are pushed and referenced **by digest**. `make k8s-up` creates the cluster, builds and pushes images, installs metrics-server, creates the Secret and deploys |
| FR-6b-7 | **Smoke tests** (`make k8s-smoke`, pytest marker `k8s`), against the cluster: <br>• every Deployment Available, the migrate and seed Jobs complete; <br>• API liveness and readiness (database connectivity); <br>• every MCP server's readiness, protected-resource metadata and 401 (through `kubectl port-forward`); <br>• authentication (real Keycloak token, 401 without); <br>• integration connectivity (fresh checks report UP; ERP orders readable); <br>• an agent run end to end; <br>• the dashboard served with its CSP; <br>• NetworkPolicies: listed flows succeed, unlisted ones time out (with positive controls), and pods in another namespace cannot reach the release; <br>• restricted pods and PSA; <br>• the API's HPA reading CPU metrics |
| FR-6b-8 | **Argo CD:** pinned install (v3.6.6) in the Kind cluster, with an AppProject limiting repositories, namespaces and cluster-scoped kinds. Applications `promoops-dev` and `promoops-staging` per environment (`values-kind.yaml`, `values-staging.yaml` in the chart). Image digests live in those values files, so promotion is a reviewed commit that changes a digest. Sync: automated with self-heal and prune for dev, manual for staging. **Local GitOps demo:** a read-only Git daemon in the Kind network serves a git-ignored **mirror** (`.gitops/repo`) holding a snapshot of the chart and the GitOps manifests. The demo's commits (a change, then its `git revert`) never touch the project's history. Argo CD syncs dev from the mirror and reconciles both commits. Rollback is `argocd app rollback` or reverting the commit |

## 3. Non-functional requirements
- **Validation:** `helm lint`, `helm template` for every environment, and kubeconform (strict, with the newest schemas it publishes: Kubernetes 1.33; the Kind cluster runs 1.37) run as `make k8s-validate`, which CI (6c) reuses.
- **Footprint:** the local values fit in a developer machine's Docker (8 GB): one replica each, small requests.
- **Honesty:** only what was actually deployed and tested is reported as working; limitations of the local cluster are documented (§5).

## 4. Acceptance criteria
| ID | Criterion |
|---|---|
| AC6b-01 | `make k8s-validate` passes for dev and staging values |
| AC6b-02 | `make k8s-up` brings every Deployment to Available in Kind; the migrate hook and the seed job complete |
| AC6b-03 | `make k8s-smoke` passes, including the agent run and the NetworkPolicy denial |
| AC6b-04 | Argo CD reports `promoops-dev` Synced and Healthy from the local Git daemon, and a committed values change is reconciled |

## 5. Limitations accepted for the local cluster
- One node; no real load balancer or TLS (NodePorts on 127.0.0.1). Ingress manifests exist but are disabled locally.
- The databases, Keycloak (dev mode) and the simulators run in-cluster for the demo. In AWS they are RDS, a managed or hardened IdP, and real integrations (6c).
- The API's HPA (Kind: 1–2 replicas) reads real CPU metrics from metrics-server; with one node it demonstrates the mechanism, not capacity.
- **Rollback over a migration** requires expand/contract migrations: by default a pod refuses a schema it does not know (`wait_for_schema`); `migrations.allowNewerSchema` accepts a newer one.
