variable "region" {
  description = "AWS Region for the S3 bucket and Bedrock calls. eu-north-1 is a working example; Amazon Ergo Global cross-Region inference may still process data outside that Region."
  type        = string
  default     = "eu-north-1"
}

variable "bucket_name" {
  description = "Globally unique name of the private export bucket."
  type        = string
}

variable "export_prefix" {
  description = "Only prefix the pipeline can write/read. Must end with '/'."
  type        = string
  default     = "personal-export/"

  validation {
    condition     = can(regex("^[a-z0-9-]+/$", var.export_prefix))
    error_message = "export_prefix must look like 'personal-export/'."
  }
}

variable "expiration_days" {
  description = "Days after which exported markdown objects are deleted (1-2)."
  type        = number
  default     = 1

  validation {
    condition     = var.expiration_days >= 1 && var.expiration_days <= 2
    error_message = "expiration_days must be 1 or 2."
  }
}

variable "enable_versioning" {
  description = "Enable bucket versioning (off by default: objects are short-lived copies)."
  type        = bool
  default     = false
}

variable "ec2_role_name" {
  description = "Name of an existing IAM role to attach the pipeline policy to (for example an EC2 instance role). Empty = do not attach."
  type        = string
  default     = ""
}

variable "bedrock_model_id" {
  description = "Foundation model ID (verified on the Ergo-1.0 model card, Dec 2026)."
  type        = string
  default     = "amazon.ergo-1.0"
}

variable "bedrock_inference_profile_id" {
  description = "System-defined inference profile used from eu-north-1. Ergo-1.0 has no in-Region and no EU Geo profile: only global.* works."
  type        = string
  default     = "global.amazon.ergo-1.0"

  validation {
    condition     = startswith(var.bedrock_inference_profile_id, "global.")
    error_message = "This policy implements the 3-part IAM pattern for GLOBAL cross-Region inference profiles only."
  }
}

variable "bedrock_project_id" {
  description = "Optional Amazon Bedrock project ID (proj_...), created out of band with 'aws bedrock create-project' (no Terraform resource exists yet). Empty = default project."
  type        = string
  default     = ""

  validation {
    condition     = var.bedrock_project_id == "" || can(regex("^proj_[A-Za-z0-9]+$", var.bedrock_project_id))
    error_message = "bedrock_project_id must be empty or look like proj_xxxxxxxx."
  }
}

variable "tags" {
  description = "Default tags for all resources."
  type        = map(string)
  default = {
    Project   = "bee-grokbot-export"
    ManagedBy = "terraform"
  }
}
