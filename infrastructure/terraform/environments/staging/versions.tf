terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # Remote state in S3 with native locking (use_lockfile). Configured at init time from backend.hcl, which
  # is not committed: `terraform init -backend-config=backend.hcl`. This project only ever runs
  # `init -backend=false` (validation); see docs/infrastructure/aws.md.
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = local.tags
  }
}
