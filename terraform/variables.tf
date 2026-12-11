variable "lambda_package_path" {
  description = "Path to the locally built Lambda ZIP, relative to this Terraform directory."
  type        = string
  default     = "build/rlm-lambda.zip"
}

variable "schedule_expression" {
  description = "EventBridge schedule expression for the audit run."
  type        = string
  default     = "rate(1 day)"
}

variable "manager_mode" {
  description = "Global enforcement mode. Keep AUDIT_ONLY until the audit and bait tests pass."
  type        = string
  default     = "AUDIT_ONLY"

  validation {
    condition     = contains(["AUDIT_ONLY", "ENFORCE"], var.manager_mode)
    error_message = "manager_mode must be AUDIT_ONLY or ENFORCE."
  }
}

variable "grace_period_hours" {
  description = "Positive grace period required by the Lambda before any eligible stop."
  type        = number
  default     = 12

  validation {
    condition     = var.grace_period_hours >= 1 && floor(var.grace_period_hours) == var.grace_period_hours
    error_message = "grace_period_hours must be a positive whole number."
  }
}

variable "max_actions_per_run" {
  description = "Maximum number of stop actions the Lambda may attempt in one run."
  type        = number
  default     = 5

  validation {
    condition     = var.max_actions_per_run >= 1 && floor(var.max_actions_per_run) == var.max_actions_per_run
    error_message = "max_actions_per_run must be a positive whole number."
  }
}

variable "missed_run_alarm_period_seconds" {
  description = "Alarm period for completed-run monitoring; align it with the schedule cadence."
  type        = number
  default     = 86400

  validation {
    condition     = var.missed_run_alarm_period_seconds >= 60 && var.missed_run_alarm_period_seconds <= 86400 && var.missed_run_alarm_period_seconds % 60 == 0
    error_message = "missed_run_alarm_period_seconds must be a multiple of 60 from 60 through 86400."
  }
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention period for the Lambda."
  type        = number
  default     = 30

  validation {
    condition     = var.log_retention_days >= 1 && floor(var.log_retention_days) == var.log_retention_days
    error_message = "log_retention_days must be a positive whole number."
  }
}

variable "enable_ec2_stop_actions" {
  description = "Enable the EC2 catalog action and its IAM permissions. Requires ENFORCE after EC2 bait tests."
  type        = bool
  default     = false

  validation {
    condition     = !var.enable_ec2_stop_actions || var.manager_mode == "ENFORCE"
    error_message = "EC2 stop actions require manager_mode=ENFORCE."
  }
}

variable "enable_ecs_stop_actions" {
  description = "Enable the ECS catalog action and its IAM permissions. Requires ENFORCE after ECS bait tests."
  type        = bool
  default     = false

  validation {
    condition     = !var.enable_ecs_stop_actions || var.manager_mode == "ENFORCE"
    error_message = "ECS stop actions require manager_mode=ENFORCE."
  }
}

variable "terraform_state_bucket_name" {
  description = "Required name of the manually created S3 backend bucket, added to the protected ARN list."
  type        = string

  validation {
    condition     = length(trimspace(var.terraform_state_bucket_name)) > 0
    error_message = "Set terraform_state_bucket_name to the manually created backend bucket."
  }
}
