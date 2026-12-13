variable "name" {
  description = "Name prefix."
  type        = string
}

variable "cluster_name" {
  description = "EKS cluster for the Pod Identity associations."
  type        = string
}

variable "app_namespace" {
  description = "Namespace of the PromoOps release."
  type        = string
}

variable "secret_arns" {
  description = "Secrets External Secrets may read."
  type        = list(string)
}

variable "secrets_kms_key_arn" {
  description = "KMS key of those secrets."
  type        = string
}

variable "assets_bucket_arn" {
  description = "Assets bucket ARN."
  type        = string
}

variable "assets_kms_key_arn" {
  description = "KMS key of the assets bucket."
  type        = string
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
