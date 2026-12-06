# Preview / gated features. No Terraform resources are confirmed for any of these yet
# (checked 2026-12-05). This module only records what your account has, so outputs and the
# app config agree. Each has a fallback documented in docs/SPEC.md section 10.1.
#
# | Feature                         | Status                               | How to enable today                         |
# |---------------------------------|--------------------------------------|---------------------------------------------|
# | Stateful guardrails / threat chk| Gated preview, us-east-1/us-west-2   | Allowlist via AWS account team / form;      |
# |                                 |                                      | API: InvokeGuardrailChecks                   |
# | AWS Greenlight                  | Preview                              | Kiro power / Claude Code plugin (reported)  |
# | IAM for agents                  | Preview                              | Console / docs when available               |
# | Bedrock Gateway (spend caps)    | Gated preview                        | Sign-up form on the Bedrock product page    |
# | 3P guardrails in AgentCore Policy| GA (Dec 1 2026), BYO vendor licence | AgentCore console: add provider             |
# | Strands Box in AgentCore Runtime| Preview                              | agentcore create --template ...strands-box  |

variable "flags" {
  type = object({
    stateful_guardrails = bool
    greenlight          = bool
    iam_for_agents      = bool
    bedrock_gateway     = bool
    third_party_guard   = bool
    strands_box         = bool
  })
}

output "summary" {
  value = {
    for k, v in var.flags : k => v ? "enabled (configure outside Terraform)" : "off -> app uses fallback"
  }
}
