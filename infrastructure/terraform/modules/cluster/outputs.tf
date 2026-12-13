output "cluster_name" {
  description = "EKS cluster name."
  value       = module.eks.cluster_name
}

output "node_security_group_id" {
  description = "Security group of the nodes: the only source allowed into the data tier."
  value       = module.eks.node_security_group_id
}
