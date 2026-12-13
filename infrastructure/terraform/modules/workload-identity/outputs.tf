output "external_secrets_role_arn" {
  description = "Role External Secrets assumes."
  value       = aws_iam_role.external_secrets.arn
}

output "catalog_mcp_role_arn" {
  description = "Role catalog-mcp assumes."
  value       = aws_iam_role.catalog_mcp.arn
}
