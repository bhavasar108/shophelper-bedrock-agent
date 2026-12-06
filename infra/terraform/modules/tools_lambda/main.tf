variable "name" {
  type = string
}

variable "role_arn" {
  type = string
}

variable "table_names" {
  type = map(string)
}

variable "log_group_names" {
  description = "Created by the observability module so retention is managed (and destroyed) by Terraform."
  type        = map(string)
}

data "archive_file" "src" {
  type        = "zip"
  source_dir  = "${path.module}/src"
  output_path = "${path.module}/build/tools.zip"
}

locals {
  env = merge(
    { for k, v in var.table_names : "TABLE_${upper(k)}" => v },
    { SHOPHELPER_RUNTIME = "none", REFUND_AUTO_LIMIT_USD = "200", STORE_DAILY_REFUND_CAP_USD = "1000" }
  )
}

resource "aws_lambda_function" "chat" {
  function_name    = "${var.name}-chat"
  role             = var.role_arn
  runtime          = "python3.12"
  handler          = "handler.chat_handler"
  filename         = data.archive_file.src.output_path
  source_code_hash = data.archive_file.src.output_base64sha256
  timeout          = 30
  memory_size      = 256
  architectures    = ["arm64"]

  environment {
    variables = local.env
  }

  logging_config {
    log_format = "JSON"
    log_group  = var.log_group_names["chat"]
  }
}

resource "aws_lambda_function" "tools" {
  function_name    = "${var.name}-tools"
  role             = var.role_arn
  runtime          = "python3.12"
  handler          = "handler.tools_handler"
  filename         = data.archive_file.src.output_path
  source_code_hash = data.archive_file.src.output_base64sha256
  timeout          = 15
  memory_size      = 256
  architectures    = ["arm64"]

  environment {
    variables = local.env
  }

  logging_config {
    log_format = "JSON"
    log_group  = var.log_group_names["tools"]
  }
}

output "chat_function_arn" {
  value = aws_lambda_function.chat.arn
}

output "chat_function_name" {
  value = aws_lambda_function.chat.function_name
}

output "chat_invoke_arn" {
  value = aws_lambda_function.chat.invoke_arn
}

output "tools_function_arn" {
  value = aws_lambda_function.tools.arn
}
