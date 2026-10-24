variable "region" {
  type    = string
  default = "us-west-2"
}

variable "environment" {
  type    = string
  default = "staging"
}

variable "domain" {
  type        = string
  description = "HTTPS host for the beta, e.g. staging.example.com (DNS validation record for ACM is output after plan/apply)"
}

variable "admin_email" {
  type        = string
  description = "Platform admin address (granted admin only after email verification)"
}

variable "alert_email" {
  type    = string
  default = ""
}

variable "image_tag" {
  type        = string
  description = "Immutable image tag pushed to ECR (e.g. the git commit SHA)"
}

variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}

variable "start_services" {
  type        = bool
  default     = false
  description = "false = create services with 0 tasks (no compute cost) until migrations, secrets and storage-init are done"
}

variable "youtube_mode" {
  type    = string
  default = "mock"
}

variable "youtube_test_channel_ids" {
  type    = string
  default = ""
}

variable "email_provider" {
  type    = string
  default = "resend"
}

variable "email_from" {
  type    = string
  default = "YouTubeFactory Beta <no-reply@example.invalid>"
}

variable "email_allowlist" {
  type        = string
  description = "SANDBOX recipients (comma-separated addresses or @domains)"
}

variable "factory_engine" {
  type        = string
  default     = "fake"
  description = "fake = no paid calls; switch to 'factory' only after the paid-generation approval"
}

variable "egress_allowlist" {
  type    = string
  default = "oauth2.googleapis.com,accounts.google.com,www.googleapis.com,youtubeanalytics.googleapis.com,api.stripe.com,api.openai.com,api.resend.com,api.postmarkapp.com"
}
