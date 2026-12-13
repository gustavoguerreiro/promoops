# PromoOps Helm chart

One chart for the whole platform (spec 6b). Every component is an entry under `components` in `values.yaml`; one template renders it. Environments:
- `values-kind.yaml`: the local Kind cluster. Deployed and tested.
- `values-staging.yaml`: the AWS shape. **Validated only.**

```bash
make k8s-validate      # helm lint, render both environments, kubeconform (strict)
make k8s-up            # Kind + local registry + images by digest + Secret + helm install
make k8s-smoke         # smoke tests against the cluster
make k8s-gitops        # Argo CD takes over the release from a local Git mirror
make k8s-gitops-demo   # a committed change and its rollback, reconciled by Argo CD
make k8s-down
```

## What each component gets, and why

Nothing is applied by default "just because". Each optional resource is switched on per component, for the reason below.

| Component | Resources beyond Deployment + Service + ServiceAccount | Why |
|---|---|---|
| inventory/orders/logistics/catalog-mcp | init container `wait-for-schema`; metrics port; HPA (staging) | Stateless, CPU-bound per request: they scale horizontally. They must not serve against an older schema. |
| api | the same, plus PDB (staging) and Ingress (staging) | The user-facing entry point: keeps one pod during voluntary disruptions. |
| worker | init container; exec liveness (`celery inspect ping`) | No HTTP API: liveness asks the worker itself. No HPA, because job concurrency is bounded by the per-job locks, not by CPU. |
| beat | exactly one replica, no HPA/PDB | Two schedulers would queue every job twice. |
| web | HTTP probes on `/healthz`; PDB and 2 replicas (staging) | Static files: cheap to replicate. |
| postgres, erp-db | PVC (`keep`, never pruned), `Recreate` strategy, sync wave -1 | One writer on a ReadWriteOnce volume; created before the apps. In AWS: RDS (disabled in staging). |
| keycloak | realm from a ConfigMap; startup probe; writable root filesystem | Dev-mode Keycloak writes under `/opt/keycloak`, the one documented exception to `readOnlyRootFilesystem`. In AWS: a managed or separately hardened identity provider. |
| redis | `noeviction`, emptyDir | Broker, locks and cache: nothing worth persisting (spec 5). In AWS: ElastiCache. |
| object-storage | PVC, identities rendered at start from the Secret | The S3 gateway is the only listener; master, volume and filer bind to loopback (review R2d-01). In AWS: S3. |
| legacy-erp, carrier-sim, catalog-sim | probes only | Local simulators of external systems. |
| migrate Job | the image digest in its name (Kind); a pre-install/PreSync hook (staging) | One migrator. With an in-cluster database, a hook would deadlock with `helm --wait` (spec 6b). |
| seed Job | post-install / PostSync hook, Kind only | Synthetic demo data; idempotent. |

**Every pod:**
- `runAsNonRoot` with an explicit UID; `seccompProfile: RuntimeDefault`;
- no privilege escalation; all capabilities dropped;
- a read-only root filesystem (except Keycloak), with emptyDirs for writable paths;
- no service-account token, because no component calls the Kubernetes API;
- requests and limits.

**NetworkPolicies:**
- Ingress and egress are denied by default; DNS is allowed.
- Each component accepts only the callers in its `ingressFrom` and reaches only its `egressTo` (or `egressExternal` CIDRs in AWS).
- Published NodePorts (Kind) and the ingress controller's namespace (staging) are the only other sources.
- Enforcement on Kind (kindnet) is real and tested: `test_network_policies_allow_listed_flows_and_deny_the_rest`, plus a manual counter-proof in which removing the policies made the denied connection succeed.

**Secrets** are never values. Each `secretEnv` entry names a key of the `promoops-secrets` Secret:
- Kind: `scripts/k8s/kind_env.py secrets` builds it from `.env` and applies it from memory.
- AWS (6c): External Secrets fills it from Secrets Manager.

## Files copied into the chart

Helm cannot read files outside its directory, so `files/` holds copies of `infrastructure/keycloak/promoops-realm.json` and `infrastructure/object-storage/s3-identities.json.tmpl`. `tests/unit/test_helm_chart_files.py` fails if a copy drifts from its source. Outside local test environments (`keycloak.testClients: false`), the password-grant E2E client is removed from the rendered realm.
