# The Worker that serves the replay demo. Terraform owns its name and address; wrangler (deploy/) only
# uploads the files. The state stays on the PC that ran this, and git ignores it.
# The provider reads its token from CLOUDFLARE_API_TOKEN. Never put a token in a file.

terraform {
  required_version = ">= 1.15"

  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.30"
    }
  }
}

variable "account_id" {
  description = "The Cloudflare account. Set in terraform.tfvars, never committed."
  type        = string
}

variable "site_enabled" {
  description = "The off switch: false takes the address offline and keeps the Worker."
  type        = bool
  default     = true
}

resource "cloudflare_worker" "demo" {
  account_id = var.account_id
  name       = "gated-crm-agent"

  # Must match workers_dev and preview_urls in deploy/wrangler.jsonc, or a deploy changes them back.
  subdomain = {
    enabled          = var.site_enabled
    previews_enabled = false
  }
}

output "worker_name" {
  value = cloudflare_worker.demo.name
}

output "site_url" {
  value = cloudflare_worker.demo.subdomain.url
}
