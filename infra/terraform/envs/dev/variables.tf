variable "region" {
  description = "us-east-1 or us-west-2 (needed for the Stateful Guardrails gated preview). Confirm Amazon Ergo availability in the region."
  type        = string
  default     = "us-east-1"
}

variable "env" {
  type    = string
  default = "dev"
}

variable "owner" {
  description = "Tag value identifying you."
  type        = string
  default     = "learner"
}

variable "ttl_date" {
  description = "Tag reminding you when to destroy this stack (YYYY-MM-DD)."
  type        = string
  default     = "2026-12-31"
}

variable "allowed_account_ids" {
  description = "Terraform refuses to run against any other account. Set TF_VAR_allowed_account_ids in the repo-root .env (never in a committed file)."
  type        = list(string)
  default     = []
}

variable "budget_email" {
  description = "Email that receives AWS Budgets alerts. Set TF_VAR_budget_email in the repo-root .env."
  type        = string
}

variable "monthly_budget_usd" {
  type    = number
  default = 20
}

variable "ergo_model_id" {
  description = "Bedrock model ID for Amazon Ergo. NOT CONFIRMED in public docs at time of writing: copy it from the Bedrock console model catalog."
  type        = string
  default     = "REPLACE_WITH_ERGO_MODEL_ID"
}

variable "fallback_model_id" {
  description = "Any tool-capable Bedrock model used when Ergo is unavailable."
  type        = string
  default     = "REPLACE_WITH_FALLBACK_MODEL_ID"
}

# ---- Feature flags (all OFF by default = cheapest, safest) ----
variable "enable_api" {
  description = "Cognito + API Gateway + chat Lambda."
  type        = bool
  default     = true
}

variable "enable_knowledge_base" {
  description = "Create the Bedrock Knowledge Base (S3 docs bucket is always created). See modules/knowledge_base/README.md."
  type        = bool
  default     = false
}

variable "enable_agentcore" {
  description = "AgentCore Runtime/Gateway/Policy. Placeholder until provider support is confirmed: deploy with the AgentCore CLI instead."
  type        = bool
  default     = false
}

variable "preview_features" {
  description = "Flags documenting which gated/preview features your account has. Terraform creates nothing for them yet."
  type = object({
    stateful_guardrails = bool
    greenlight          = bool
    iam_for_agents      = bool
    bedrock_gateway     = bool
    third_party_guard   = bool
    strands_box         = bool
  })
  default = {
    stateful_guardrails = false
    greenlight          = false
    iam_for_agents      = false
    bedrock_gateway     = false
    third_party_guard   = false
    strands_box         = false
  }
}
