variable "aws_region" {
  description = "AWS region to deploy into"
  type        = string
  default     = "eu-west-1"
}

variable "project_name" {
  description = "Prefix used for all resource names"
  type        = string
  default     = "odooassistant"
}

variable "mcp_resource_url" {
  description = "Public HTTPS URL this server is reachable at, used for OAuth callback URLs (e.g. the Lightsail container service URL, known only after the first deploy — a custom domain avoids the chicken-and-egg problem)"
  type        = string
}

variable "cognito_domain_prefix" {
  description = "Prefix for the Cognito Hosted UI domain, e.g. \"odooassistant\" -> odooassistant.auth.<region>.amazoncognito.com. Must be globally unique."
  type        = string
}

variable "db_master_password" {
  description = "Master password for the Lightsail Postgres instance. Pass via TF_VAR_db_master_password, never commit it."
  type        = string
  sensitive   = true
}

variable "container_power" {
  description = "Lightsail container service power (nano, micro, small, medium, large, xlarge)"
  type        = string
  default     = "nano"
}

variable "container_scale" {
  description = "Number of nodes for the container service"
  type        = number
  default     = 1
}

variable "db_bundle_id" {
  description = "Lightsail database bundle (size/plan) id"
  type        = string
  default     = "micro_2_0"
}
