output "postgres_endpoint" {
  description = "PostgreSQL endpoint (private)."
  value       = aws_db_instance.postgres.address
}

output "redis_endpoint" {
  description = "Redis primary endpoint (private, TLS)."
  value       = aws_elasticache_replication_group.redis.primary_endpoint_address
}

output "assets_bucket_arn" {
  description = "Assets bucket ARN."
  value       = aws_s3_bucket.assets.arn
}

output "assets_kms_key_arn" {
  description = "KMS key encrypting the assets."
  value       = aws_kms_key.assets.arn
}

output "app_secret_arn" {
  description = "Application secret ARN."
  value       = aws_secretsmanager_secret.app.arn
}

output "redis_secret_arn" {
  description = "Redis auth token secret ARN."
  value       = aws_secretsmanager_secret.redis.arn
}

output "secrets_kms_key_arn" {
  description = "KMS key encrypting the secrets."
  value       = aws_kms_key.secrets.arn
}
