output "vpc_id" {
  description = "VPC ID."
  value       = module.vpc.vpc_id
}

output "private_subnet_ids" {
  description = "Private application subnets (EKS nodes and pods)."
  value       = module.vpc.private_subnets
}

output "database_subnet_group" {
  description = "DB subnet group in the private data subnets."
  value       = module.vpc.database_subnet_group_name
}

output "database_subnet_ids" {
  description = "Private data subnets (RDS, ElastiCache)."
  value       = module.vpc.database_subnets
}
