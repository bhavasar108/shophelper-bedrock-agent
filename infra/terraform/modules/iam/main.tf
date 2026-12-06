# Roles. Least privilege; see docs/SPEC.md section 11.
# "IAM for agents" (preview) would replace/augment agent_runtime with a verifiable agent
# identity issuing short-lived per-task credentials. No Terraform resource confirmed yet.

variable "name" {
  type = string
}

variable "region" {
  type = string
}

variable "account_id" {
  type = string
}

variable "table_arns" {
  type = list(string)
}

variable "guardrail_arn" {
  type = string
}

variable "model_ids" {
  type = list(string)
}

variable "kb_docs_bucket_arn" {
  type = string
}

# ---------- Agent runtime role (AgentCore Runtime execution role) ----------
data "aws_iam_policy_document" "agent_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.account_id]
    }
  }
}

resource "aws_iam_role" "agent_runtime" {
  name               = "${var.name}-agent-runtime"
  assume_role_policy = data.aws_iam_policy_document.agent_trust.json
}

data "aws_iam_policy_document" "agent" {
  statement {
    sid     = "InvokeApprovedModelsOnly"
    actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream", "bedrock:Converse", "bedrock:ConverseStream"]
    resources = flatten([
      for m in var.model_ids : [
        "arn:aws:bedrock:${var.region}::foundation-model/${m}",
        "arn:aws:bedrock:*:${var.account_id}:inference-profile/${m}",
      ]
    ])
  }
  statement {
    sid       = "ApplyOurGuardrailOnly"
    actions   = ["bedrock:ApplyGuardrail"]
    resources = [var.guardrail_arn]
  }
  statement {
    sid       = "KnowledgeBaseRetrieve"
    actions   = ["bedrock:Retrieve"]
    resources = ["arn:aws:bedrock:${var.region}:${var.account_id}:knowledge-base/*"] # narrow to the KB ARN once created
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:${var.region}:${var.account_id}:log-group:/aws/bedrock-agentcore/*"]
  }
  statement {
    sid       = "Traces"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "cloudwatch:PutMetricData"]
    resources = ["*"]
  }
  # NOTE: no DynamoDB access. The agent reaches data only through tools (Gateway -> Lambda).
}

resource "aws_iam_role_policy" "agent" {
  name   = "agent-permissions"
  role   = aws_iam_role.agent_runtime.id
  policy = data.aws_iam_policy_document.agent.json
}

# ---------- Tool Lambda role ----------
data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "tools_lambda" {
  name               = "${var.name}-tools-lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

data "aws_iam_policy_document" "tools" {
  statement {
    actions   = ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:ConditionCheckItem", "dynamodb:TransactWriteItems"]
    resources = concat(var.table_arns, [for a in var.table_arns : "${a}/index/*"])
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:${var.region}:${var.account_id}:log-group:/aws/lambda/${var.name}-*:*"]
  }
}

resource "aws_iam_role_policy" "tools" {
  name   = "tools-permissions"
  role   = aws_iam_role.tools_lambda.id
  policy = data.aws_iam_policy_document.tools.json
}

# ---------- Supervisor actions role (approvals run as this, not as the agent) ----------
data "aws_iam_policy_document" "supervisor_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.tools_lambda.arn]
    }
  }
}

resource "aws_iam_role" "supervisor_actions" {
  name               = "${var.name}-supervisor-actions"
  assume_role_policy = data.aws_iam_policy_document.supervisor_trust.json
}

resource "aws_iam_role_policy" "supervisor" {
  name = "supervisor-refund-write"
  role = aws_iam_role.supervisor_actions.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:GetItem", "dynamodb:Query"]
      Resource = var.table_arns
    }]
  })
}

output "agent_runtime_role_arn" {
  value = aws_iam_role.agent_runtime.arn
}

output "tools_lambda_role_arn" {
  value = aws_iam_role.tools_lambda.arn
}

output "supervisor_actions_role_arn" {
  value = aws_iam_role.supervisor_actions.arn
}
