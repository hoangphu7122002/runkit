# The GPU job gateway. Build first: python scripts/build_lambda.py; settings: python scripts/put_config.py.
# Local state on purpose: one operator. It holds no secret (the SSM parameter is not managed here).
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 6.28" }
    archive = { source = "hashicorp/archive", version = "~> 2.7" }
  }
}

variable "profile" {
  type    = string
  default = "my-aws-profile"
}

variable "table" {
  type    = string
  default = ""
}

provider "aws" {
  region              = "ap-southeast-1"
  profile             = var.profile
  allowed_account_ids = ["123456789012"] # shared with other projects: never the wrong one
  default_tags {
    tags = { project = "rkgw" }
  }
}

provider "aws" {
  alias               = "us_east_1"
  region              = "us-east-1"
  profile             = var.profile
  allowed_account_ids = ["123456789012"]
  default_tags {
    tags = { project = "rkgw" }
  }
}

module "gateway" {
  source = "../../modules/gateway"
  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }
  domain = "rk.example.com"
  zone   = "example.com"
  bucket = "my-gateway-bucket"
  zip    = "${path.root}/../../../dist/lambda/rkgw.zip"
  table  = var.table

  enable_ecs = true
  enable_sqs = false
}

output "api_url" {
  value = module.gateway.api_url
}

output "web_url" {
  value = module.gateway.web_url
}
