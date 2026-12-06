variable "name" {
  type = string
}

variable "region" {
  type = string
}

resource "aws_cloudwatch_log_group" "lambda" {
  for_each          = toset(["chat", "tools"])
  name              = "/aws/lambda/${var.name}-${each.key}"
  retention_in_days = 7
}

# AgentCore Runtime creates its own log groups (/aws/bedrock-agentcore/...) that Terraform
# does not own. infra/scripts/cleanup-orphans.ps1 removes them after destroy.

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = "${var.name}-overview"
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6
        properties = {
          title   = "Guardrail interventions by layer"
          region  = var.region
          stat    = "Sum"
          period  = 3600
          metrics = [["ShopHelper", "Interventions", "layer", "L1"], ["ShopHelper", "Interventions", "layer", "L2"], ["ShopHelper", "Interventions", "layer", "L3"]]
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6
        properties = {
          title   = "Refunds (USD) by actor"
          region  = var.region
          stat    = "Sum"
          period  = 3600
          metrics = [["ShopHelper", "RefundUSD", "actor", "agent"], ["ShopHelper", "RefundUSD", "actor", "supervisor"]]
        }
      }
    ]
  })
}

output "lambda_log_group_names" {
  value = { for k, g in aws_cloudwatch_log_group.lambda : k => g.name }
}
