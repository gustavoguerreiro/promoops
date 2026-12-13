variable "name" {
  description = "Name prefix for every resource."
  type        = string
}

variable "region" {
  description = "AWS region (for VPC endpoint service names)."
  type        = string
}

variable "cidr" {
  description = "VPC CIDR. Must match the NetworkPolicy egress CIDRs in the Helm staging values."
  type        = string
}

variable "azs" {
  description = "Exactly three availability zones."
  type        = list(string)
  validation {
    condition     = length(var.azs) == 3
    error_message = "Use three availability zones."
  }
}

variable "single_nat_gateway" {
  description = "One shared NAT gateway (cheaper, one AZ dependency) instead of one per AZ."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
  default     = {}
}
