locals {
  name = "shophelper-${var.env}"
}

data "aws_caller_identity" "current" {}

module "data" {
  source = "../../modules/data"
  name   = local.name
}

module "guardrail" {
  source = "../../modules/guardrail"
  name   = local.name
}

module "knowledge_base" {
  source     = "../../modules/knowledge_base"
  name       = local.name
  account_id = data.aws_caller_identity.current.account_id
  docs_dir   = "${path.root}/../../../../mock-data/kb"
  enable_kb  = var.enable_knowledge_base
}

module "iam" {
  source             = "../../modules/iam"
  name               = local.name
  region             = var.region
  account_id         = data.aws_caller_identity.current.account_id
  table_arns         = module.data.table_arns
  guardrail_arn      = module.guardrail.guardrail_arn
  model_ids          = [var.ergo_model_id, var.fallback_model_id]
  kb_docs_bucket_arn = module.knowledge_base.docs_bucket_arn
}

module "observability" {
  source = "../../modules/observability"
  name   = local.name
  region = var.region
}

module "tools_lambda" {
  source          = "../../modules/tools_lambda"
  name            = local.name
  role_arn        = module.iam.tools_lambda_role_arn
  table_names     = module.data.table_names
  log_group_names = module.observability.lambda_log_group_names
}

module "api" {
  count            = var.enable_api ? 1 : 0
  source           = "../../modules/api"
  name             = local.name
  region           = var.region
  chat_lambda_arn  = module.tools_lambda.chat_function_arn
  chat_lambda_name = module.tools_lambda.chat_function_name
  chat_invoke_arn  = module.tools_lambda.chat_invoke_arn
}

module "agentcore" {
  source             = "../../modules/agentcore"
  name               = local.name
  enabled            = var.enable_agentcore
  execution_role_arn = module.iam.agent_runtime_role_arn
  model_id           = var.ergo_model_id
  guardrail_id       = module.guardrail.guardrail_id
  guardrail_version  = module.guardrail.guardrail_version
}

module "preview_features" {
  source = "../../modules/preview_features"
  flags  = var.preview_features
}

module "budgets" {
  source             = "../../modules/budgets"
  name               = local.name
  monthly_budget_usd = var.monthly_budget_usd
  email              = var.budget_email
}
