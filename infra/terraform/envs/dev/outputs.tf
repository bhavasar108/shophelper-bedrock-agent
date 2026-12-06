output "guardrail_id" {
  value = module.guardrail.guardrail_id
}

output "guardrail_version" {
  value = module.guardrail.guardrail_version
}

output "table_names" {
  value = module.data.table_names
}

output "kb_docs_bucket" {
  value = module.knowledge_base.docs_bucket_name
}

output "agent_runtime_role_arn" {
  value = module.iam.agent_runtime_role_arn
}

output "api_endpoint" {
  value = var.enable_api ? module.api[0].api_endpoint : null
}

output "cognito_user_pool_id" {
  value = var.enable_api ? module.api[0].user_pool_id : null
}

output "preview_feature_status" {
  value = module.preview_features.summary
}
