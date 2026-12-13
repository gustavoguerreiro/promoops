variable "name" {
  description = "Name prefix."
  type        = string
}

variable "vpc_id" {
  description = "VPC ID."
  type        = string
}

variable "node_security_group_id" {
  description = "EKS node security group: the only source allowed into the data tier."
  type        = string
}

variable "db_subnet_group" {
  description = "DB subnet group (private data subnets)."
  type        = string
}

variable "data_subnet_ids" {
  description = "Private data subnets for ElastiCache."
  type        = list(string)
}

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
}

variable "multi_az" {
  description = "Standby replica in a second AZ."
  type        = bool
}

variable "backup_retention_days" {
  description = "Automated backup retention (point-in-time recovery window)."
  type        = number
}

variable "redis_node_type" {
  description = "ElastiCache node type."
  type        = string
}

variable "account_suffix" {
  description = "Suffix making the bucket name globally unique (e.g. the account ID)."
  type        = string
}

variable "secret_prefix" {
  description = "Secrets Manager name prefix for this environment, e.g. promoops/staging."
  type        = string
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
