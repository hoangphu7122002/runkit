variable "bucket" {
  description = "Existing bucket; the gateway reads pool/* only"
  type        = string
}

variable "zip" {
  description = "Package from scripts/build_lambda.py"
  type        = string
}

variable "table" {
  description = "Read the state from this table instead of rkgw-state: only after a restore (docs/runbooks/operate.md)"
  type        = string
  default     = ""
}

variable "config_param" {
  description = "SSM SecureString written by scripts/put_config.py"
  type        = string
  default     = "/rkgw/config"
}

variable "s3_events" {
  description = "Tick at once when a run ends. Terraform then owns the WHOLE notification configuration of the bucket: false if anybody else needs one"
  type        = bool
  default     = true
}

variable "domain" {
  description = "Address of the web page, like rk.example.com. Empty: only the function URL"
  type        = string
  default     = ""
}

variable "zone" {
  description = "Existing Route 53 zone that holds `domain`"
  type        = string
  default     = ""
}

variable "enable_ecs" {
  description = "Flows: run long or big function steps on Fargate Spot"
  type        = bool
  default     = true
}

variable "enable_sqs" {
  description = "Flows: a queue that takes jobs from other programs"
  type        = bool
  default     = false
}
