# Scan exceptions (spec 6c, FR-6c-7)

`make scan` fails on any finding not listed here. Each exception is scoped to specific paths in `.trivyignore.yaml` and has a compensating control.

| Scanner | ID | Where | Why it is accepted | Compensating control |
|---|---|---|---|---|
| Trivy config | KSV-0014 (writable root filesystem) | `templates/components.yaml`: the Keycloak container only | Keycloak in dev mode writes its store and build cache under `/opt/keycloak`. It runs only on the local Kind cluster and is disabled in staging. | `test_only_keycloak_has_a_writable_root_filesystem` fails if any other component turns `readOnlyRootFilesystem` off. Keycloak still runs non-root, with no capabilities, no privilege escalation, and under PSA `restricted`. |
| Trivy config | AWS-0104 (unrestricted egress) | `terraform-aws-modules/eks` node security group (module default) | Nodes pull public images through NAT. | Pod egress is limited by NetworkPolicies enforced by the VPC CNI, to listed flows and the VPC CIDR. **Production:** mirror every image to ECR and restrict node egress to the VPC endpoints. |

No secret-scanning (gitleaks) or dependency-audit (pip-audit, npm audit) exceptions exist.
