variable "name" {
  description = "Cluster name."
  type        = string
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version."
  type        = string
}

variable "vpc_id" {
  description = "VPC ID."
  type        = string
}

variable "subnet_ids" {
  description = "Private subnets for the nodes and the control-plane ENIs."
  type        = list(string)
}

variable "node_instance_types" {
  description = "Node instance types."
  type        = list(string)
}

variable "node_min" {
  description = "Minimum (and initial) node count."
  type        = number
}

variable "node_max" {
  description = "Maximum node count."
  type        = number
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
