terraform {
  required_version = ">= 1.9"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.6"
    }
  }
}

provider "aws" {
  region = var.region
  # Wrong-account guard: set TF_VAR_allowed_account_ids in the repo-root .env
  allowed_account_ids = length(var.allowed_account_ids) > 0 ? var.allowed_account_ids : null
  default_tags {
    tags = {
      Project = "shophelper"
      Env     = var.env
      Owner   = var.owner
      TTL     = var.ttl_date
    }
  }
}
