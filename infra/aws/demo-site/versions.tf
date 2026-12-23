terraform {
  required_version = ">= 1.15"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # The bucket comes from infra/bootstrap and is passed at init, because a backend block cannot
  # use variables: terraform init -backend-config="bucket=<state_bucket>"
  backend "s3" {
    key          = "demo-site/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
  }
}

# CloudFront's WAF and the pricing plan API only exist in us-east-1.
provider "aws" {
  region = "us-east-1"

  default_tags {
    tags = { project = "gated-crm-agent" }
  }
}
