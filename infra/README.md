# Infrastructure (Terraform)

Creates the **cheap, disposable** ShopHelper cloud footprint and tears it down. Design: `docs/SPEC.md` §6, §12, §16.

## What gets created (default flags)
| Module | Resources | Idle cost |
|--------|-----------|-----------|
| `data` | 7 DynamoDB tables, on-demand | ~$0 |
| `guardrail` | `aws_bedrock_guardrail` + version (layer L1) | $0 (pay per `ApplyGuardrail` call) |
| `knowledge_base` | private S3 bucket + policy/FAQ docs. The KB itself is **off** (see module comments) | cents |
| `iam` | agent runtime role, tools Lambda role, supervisor-actions role | $0 |
| `tools_lambda` | 2 stub Lambdas (arm64, python3.12) | $0 |
| `api` | Cognito user pool + groups, HTTP API with JWT authorizer, throttling | $0 idle |
| `observability` | log groups (7-day retention), CloudWatch dashboard | dashboard ≈ $3/month after the free tier (3 free) |
| `budgets` | $20/month budget with 50 % / 80 % / 100 %-forecast alerts | $0 (first 2 budgets free) |
| `agentcore` | **placeholder**: deploy with the AgentCore CLI until provider support is confirmed | — |
| `preview_features` | nothing; records which previews your account has | — |

## Workflow (PowerShell)
```powershell
cd infra/terraform/envs/dev
. ..\..\..\..\scripts\load-env.ps1                       # TF_VAR_* + AWS_PROFILE from the repo-root .env
aws sts get-caller-identity                            # confirm the RIGHT account
terraform init
terraform plan -out tfplan                             # READ the plan
terraform apply tfplan
```
Tear down at the end of every session:
```powershell
terraform destroy
../../../scripts/cleanup-orphans.ps1          # dry run: lists leftovers
../../../scripts/cleanup-orphans.ps1 -Delete  # after checking the list
```
Validate without AWS credentials: `./infra/scripts/validate.ps1` (uses local terraform, or Docker).

## ⚠️ Cost safety
- Run `plan` before every `apply`, and read it. Look for anything with an hourly charge.
- **Never** switch the KB to OpenSearch Serverless "just to try": it has a minimum capacity billed every hour, even when idle. Use S3 Vectors.
- The budget **alerts**; it does not **stop** spending. Per-user hard caps come from Bedrock Gateway (gated preview) or the app's SpendLedger fallback.
- AgentCore Runtime is pay-per-use, but log groups and ECR images it creates are not owned by Terraform. Run the cleanup script.
- Previews may start billing at GA. Re-check pricing pages before leaving anything running.
- Tags `Project=shophelper` and `TTL=<date>` are on every resource, so leftovers are easy to find.

## Unverified items (check before first apply)
1. Amazon Ergo model ID and region availability: copy from the Bedrock console.
2. `hashicorp/aws` support for `aws_bedrockagentcore_*` and for an S3 Vectors KB storage type.
3. Content-filter tier block on `aws_bedrock_guardrail` (optional).
