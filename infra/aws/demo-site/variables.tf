variable "alert_email" {
  description = "Gets the budget emails. Set in terraform.tfvars, never committed."
  type        = string
}

variable "site_enabled" {
  description = "The off switch: false takes the site offline and keeps everything else."
  type        = bool
  default     = true
}

variable "github_subject" {
  description = "The only GitHub Actions identity that may upload: this repo, on main."
  type        = string
  default     = "repo:ericrangel776@152134719/gated-crm-agent@1506025041:ref:refs/heads/main"
}
