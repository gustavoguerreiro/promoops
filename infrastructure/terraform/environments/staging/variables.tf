variable "region" {
  description = "AWS region."
  type        = string
  default     = "us-east-1"
}

variable "azs" {
  description = "Three availability zones in the region."
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}

variable "account_id" {
  description = "AWS account ID (bucket name suffix). Placeholder: nothing is deployed by this project."
  type        = string
  default     = "123456789012"
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version."
  type        = string
  default     = "1.34"
}
