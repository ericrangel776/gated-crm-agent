# The plan covers the site. This catches anything else that costs money. It warns, it does not stop.

resource "aws_budgets_budget" "monthly" {
  name         = "gated-crm-agent-monthly"
  budget_type  = "COST"
  limit_amount = "1"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_types {
    include_credit = false # sign-up credits would hide a charge
  }

  dynamic "notification" {
    for_each = [50, 100]

    content {
      notification_type          = "ACTUAL"
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      subscriber_email_addresses = [var.alert_email]
    }
  }
}
