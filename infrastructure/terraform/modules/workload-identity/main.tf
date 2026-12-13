# Per-workload AWS permissions through EKS Pod Identity (spec 6c, FR-6c-5). Each role trusts the Pod Identity
# service and is bound to exactly one namespace/ServiceAccount; each policy names exactly the resources it
# needs. No node role is used by pods (IMDS hop limit 1 in the cluster module).
data "aws_caller_identity" "current" {}

data "aws_iam_policy_document" "pod_identity_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    # Only Pod Identity acting for this account's clusters (review R6c-10).
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

# External Secrets: read this environment's application secrets, nothing else.
resource "aws_iam_role" "external_secrets" {
  name               = "${var.name}-external-secrets"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
  tags               = var.tags
}

data "aws_iam_policy_document" "external_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
    resources = var.secret_arns
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [var.secrets_kms_key_arn]
  }
}

resource "aws_iam_role_policy" "external_secrets" {
  name   = "read-app-secrets"
  role   = aws_iam_role.external_secrets.id
  policy = data.aws_iam_policy_document.external_secrets.json
}

resource "aws_eks_pod_identity_association" "external_secrets" {
  cluster_name    = var.cluster_name
  namespace       = "external-secrets"
  service_account = "external-secrets"
  role_arn        = aws_iam_role.external_secrets.arn
}

# catalog-mcp: read product assets (HEAD + presigned GET), never list, write or delete (mirrors ADR-0008's
# read-only app identity in the local object store).
resource "aws_iam_role" "catalog_mcp" {
  name               = "${var.name}-catalog-mcp"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
  tags               = var.tags
}

data "aws_iam_policy_document" "catalog_mcp" {
  statement {
    actions   = ["s3:GetObject"]
    resources = ["${var.assets_bucket_arn}/*"]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [var.assets_kms_key_arn]
  }
}

resource "aws_iam_role_policy" "catalog_mcp" {
  name   = "read-assets"
  role   = aws_iam_role.catalog_mcp.id
  policy = data.aws_iam_policy_document.catalog_mcp.json
}

resource "aws_eks_pod_identity_association" "catalog_mcp" {
  cluster_name    = var.cluster_name
  namespace       = var.app_namespace
  service_account = "catalog-mcp"
  role_arn        = aws_iam_role.catalog_mcp.arn
}
