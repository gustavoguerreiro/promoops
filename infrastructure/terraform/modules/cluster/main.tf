# EKS (spec 6c, FR-6c-5): private API endpoint, Kubernetes Secrets encrypted with a KMS key, control-plane
# logs, managed nodes in private subnets, and EKS Pod Identity for per-workload AWS permissions. The VPC CNI
# enforces Kubernetes NetworkPolicies, so the chart's policies apply on EKS as they do on Kind.
module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "21.30.2"

  name               = var.name
  kubernetes_version = var.kubernetes_version

  vpc_id     = var.vpc_id
  subnet_ids = var.subnet_ids

  # No public API endpoint: operators and CI reach it through the VPC (VPN, bastion or runners inside).
  endpoint_public_access  = false
  endpoint_private_access = true

  encryption_config = { resources = ["secrets"] }
  enabled_log_types = ["api", "audit", "authenticator"]

  enable_cluster_creator_admin_permissions = true

  addons = {
    coredns                = {}
    kube-proxy             = {}
    eks-pod-identity-agent = { before_compute = true }
    vpc-cni = {
      before_compute       = true
      configuration_values = jsonencode({ enableNetworkPolicy = "true" })
    }
  }

  eks_managed_node_groups = {
    general = {
      instance_types = var.node_instance_types
      min_size       = var.node_min
      max_size       = var.node_max
      desired_size   = var.node_min
      # IMDSv2 only, one hop: pods cannot borrow the node's instance role through the metadata service.
      metadata_options = {
        http_endpoint               = "enabled"
        http_tokens                 = "required"
        http_put_response_hop_limit = 1
      }
    }
  }

  tags = var.tags
}
