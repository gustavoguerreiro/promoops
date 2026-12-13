# Staging on AWS (spec 6c). Defined and validated only: never planned against or applied to an account by
# this project. The Helm staging values (infrastructure/helm/promoops/values-staging.yaml) describe the
# workloads that run on it.
locals {
  name = "promoops-staging"
  tags = {
    Project     = "promoops"
    Environment = "staging"
    ManagedBy   = "terraform"
  }
}

module "network" {
  source = "../../modules/network"

  name               = local.name
  region             = var.region
  cidr               = "10.20.0.0/16" # matches egressExternal in values-staging.yaml
  azs                = var.azs
  single_nat_gateway = true # staging: one NAT gateway; production uses one per AZ
  tags               = local.tags
}

module "cluster" {
  source = "../../modules/cluster"

  name                = local.name
  kubernetes_version  = var.kubernetes_version
  vpc_id              = module.network.vpc_id
  subnet_ids          = module.network.private_subnet_ids
  node_instance_types = ["m7i.large"]
  node_min            = 2
  node_max            = 4
  tags                = local.tags
}

module "data" {
  source = "../../modules/data"

  name                   = local.name
  vpc_id                 = module.network.vpc_id
  node_security_group_id = module.cluster.node_security_group_id
  db_subnet_group        = module.network.database_subnet_group
  data_subnet_ids        = module.network.database_subnet_ids
  db_instance_class      = "db.t4g.medium"
  multi_az               = false # staging; production: true
  backup_retention_days  = 7
  redis_node_type        = "cache.t4g.small"
  account_suffix         = var.account_id
  secret_prefix          = "promoops/staging"
  tags                   = local.tags
}

module "registry" {
  source = "../../modules/registry"

  repositories = ["promoops", "promoops-web", "promoops-legacy-erp", "promoops-carrier-sim", "promoops-catalog-sim"]
  tags         = local.tags
}

module "workload_identity" {
  source = "../../modules/workload-identity"

  name                = local.name
  cluster_name        = module.cluster.cluster_name
  app_namespace       = "promoops-staging"
  secret_arns         = [module.data.app_secret_arn, module.data.redis_secret_arn]
  secrets_kms_key_arn = module.data.secrets_kms_key_arn
  assets_bucket_arn   = module.data.assets_bucket_arn
  assets_kms_key_arn  = module.data.assets_kms_key_arn
  tags                = local.tags
}
