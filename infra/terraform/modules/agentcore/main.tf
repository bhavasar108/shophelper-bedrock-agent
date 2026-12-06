# AgentCore Runtime / Gateway / Policy.
#
# STATUS: placeholder. Two supported ways to deploy the agent:
#   A) AgentCore CLI / starter toolkit (recommended until provider support is confirmed):
#        agentcore configure ... ; agentcore launch ; agentcore destroy
#      Pass execution_role_arn from this stack's outputs so IAM stays in Terraform.
#   B) Terraform: newer hashicorp/aws releases add aws_bedrockagentcore_* resources.
#      Check `terraform providers schema -json | Select-String bedrockagentcore` for your
#      pinned version, then replace the commented block below.
#
# Cedar policy for AgentCore Policy (BR-1, BR-6, BR-7): see ./policies/shophelper.cedar

variable "name" {
  type = string
}

variable "enabled" {
  type    = bool
  default = false
}

variable "execution_role_arn" {
  type = string
}

variable "model_id" {
  type = string
}

variable "guardrail_id" {
  type = string
}

variable "guardrail_version" {
  type = string
}

# resource "aws_bedrockagentcore_agent_runtime" "shophelper" {
#   count              = var.enabled ? 1 : 0
#   agent_runtime_name = replace("${var.name}_agent", "-", "_")
#   role_arn           = var.execution_role_arn
#   agent_runtime_artifact {
#     container_configuration {
#       container_uri = "<account>.dkr.ecr.<region>.amazonaws.com/shophelper-agent:latest"
#     }
#   }
#   network_configuration {
#     network_mode = "PUBLIC"
#   }
#   environment_variables = {
#     MODEL_ID          = var.model_id
#     GUARDRAIL_ID      = var.guardrail_id
#     GUARDRAIL_VERSION = var.guardrail_version
#   }
# }

output "runtime_env" {
  description = "Environment the agent container expects (use with the AgentCore CLI)."
  value = {
    MODEL_ID          = var.model_id
    GUARDRAIL_ID      = var.guardrail_id
    GUARDRAIL_VERSION = var.guardrail_version
  }
}
