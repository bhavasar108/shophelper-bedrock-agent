# DynamoDB tables (on-demand = $0 when idle). Schema: docs/SPEC.md section 8.

variable "name" {
  type = string
}

resource "aws_dynamodb_table" "customers" {
  name         = "${var.name}-customers"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "customer_id"

  attribute {
    name = "customer_id"
    type = "S"
  }
  attribute {
    name = "email"
    type = "S"
  }

  global_secondary_index {
    name            = "email-index"
    hash_key        = "email"
    projection_type = "KEYS_ONLY"
  }

  server_side_encryption {
    enabled = true
  }
}

resource "aws_dynamodb_table" "orders" {
  name         = "${var.name}-orders"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "customer_id"
  range_key    = "order_id"

  attribute {
    name = "customer_id"
    type = "S"
  }
  attribute {
    name = "order_id"
    type = "S"
  }

  global_secondary_index {
    name            = "order_id-index"
    hash_key        = "order_id"
    projection_type = "ALL"
  }
}

resource "aws_dynamodb_table" "products" {
  name         = "${var.name}-products"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "sku"

  attribute {
    name = "sku"
    type = "S"
  }
}

resource "aws_dynamodb_table" "refunds" {
  name         = "${var.name}-refunds"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "order_id"
  range_key    = "refund_id"

  attribute {
    name = "order_id"
    type = "S"
  }
  attribute {
    name = "refund_id"
    type = "S"
  }
  attribute {
    name = "customer_id"
    type = "S"
  }
  attribute {
    name = "created_at"
    type = "S"
  }

  global_secondary_index {
    name            = "customer-date-index"
    hash_key        = "customer_id"
    range_key       = "created_at"
    projection_type = "ALL"
  }
}

resource "aws_dynamodb_table" "cases" {
  name         = "${var.name}-cases"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "case_id"

  attribute {
    name = "case_id"
    type = "S"
  }
  attribute {
    name = "status"
    type = "S"
  }
  attribute {
    name = "created_at"
    type = "S"
  }
  attribute {
    name = "customer_id"
    type = "S"
  }

  global_secondary_index {
    name            = "status-created-index"
    hash_key        = "status"
    range_key       = "created_at"
    projection_type = "ALL"
  }

  # Phase 1 Step 9: Repo.list_cases(customer_id) (escalate_to_human looks for an open case)
  global_secondary_index {
    name            = "customer-created-index"
    hash_key        = "customer_id"
    range_key       = "created_at"
    projection_type = "ALL"
  }
}

resource "aws_dynamodb_table" "audit_log" {
  name         = "${var.name}-audit-log"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "day"
  range_key    = "ts_event"

  attribute {
    name = "day"
    type = "S"
  }
  attribute {
    name = "ts_event"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

# Fallback for Bedrock Gateway spend caps (gated preview).
resource "aws_dynamodb_table" "spend_ledger" {
  name         = "${var.name}-spend-ledger"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "principal"
  range_key    = "day"

  attribute {
    name = "principal"
    type = "S"
  }
  attribute {
    name = "day"
    type = "S"
  }
}

locals {
  tables = {
    customers    = aws_dynamodb_table.customers
    orders       = aws_dynamodb_table.orders
    products     = aws_dynamodb_table.products
    refunds      = aws_dynamodb_table.refunds
    cases        = aws_dynamodb_table.cases
    audit_log    = aws_dynamodb_table.audit_log
    spend_ledger = aws_dynamodb_table.spend_ledger
  }
}

output "table_names" {
  value = { for k, t in local.tables : k => t.name }
}

output "table_arns" {
  value = [for t in local.tables : t.arn]
}
