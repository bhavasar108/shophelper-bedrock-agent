# Outer safety net. AWS Budgets alerts do NOT stop spending; they email you.
# Per-user caps: Bedrock Gateway (gated preview) or the SpendLedger fallback in the app.

variable "name" {
  type = string
}

variable "monthly_budget_usd" {
  type = number
}

variable "email" {
  type = string
}

resource "aws_budgets_budget" "monthly" {
  name         = "${var.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  # Account-wide by default. To scope to this project, activate the "Project" cost
  # allocation tag in Billing, then uncomment:
  # cost_filter {
  #   name   = "TagKeyValue"
  #   values = ["user:Project$shophelper"]
  # }

  dynamic "notification" {
    for_each = [
      { threshold = 50, type = "ACTUAL" },
      { threshold = 80, type = "ACTUAL" },
      { threshold = 100, type = "FORECASTED" },
    ]
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value.threshold
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value.type
      subscriber_email_addresses = [var.email]
    }
  }
}
