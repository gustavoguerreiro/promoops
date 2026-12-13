output "cluster_name" {
  description = "EKS cluster (registered with Argo CD as staging-eks)."
  value       = module.cluster.cluster_name
}

output "ecr_repositories" {
  description = "Image repositories for the release workflow."
  value       = module.registry.repository_urls
}

output "postgres_endpoint" {
  description = "RDS endpoint for PROMOOPS_DATABASE_URL (stored in the app secret, not here)."
  value       = module.data.postgres_endpoint
}

output "redis_endpoint" {
  description = "ElastiCache endpoint for PROMOOPS_REDIS_URL (rediss://)."
  value       = module.data.redis_endpoint
}

output "workload_roles" {
  description = "Pod Identity roles."
  value = {
    external_secrets = module.workload_identity.external_secrets_role_arn
    catalog_mcp      = module.workload_identity.catalog_mcp_role_arn
  }
}
