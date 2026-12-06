# ShopHelper — a guarded customer-support agent on AWS Bedrock

A learning project. ShopHelper is a refund and order-status agent for a fictional online store (*Maple & Moss Home Goods*). It is built to use every Bedrock / AgentCore guardrail layer, plus the re:Invent 2026 launches: Amazon Ergo, Stateful Guardrails, third-party guardrails in AgentCore Policy, AWS Greenlight, IAM for agents, Bedrock Gateway spend caps, AgentCore Runtime, and later Claude Managed Agents for Amazon Bedrock.

> **Phase 0 (this commit): planning only.** It includes the spec, mock data, UI mockups, Terraform scaffold and local-dev skeleton. The agent itself is Phase 1. Status of each feature (GA / preview / gated, with sources) is in [`docs/SPEC.md` §10.1](docs/SPEC.md#101-summary-matrix).

## Project layout
```
docs/SPEC.md                    Product + technical spec (start here)
docs/PHASE0-SETUP.md            Install software + prepare the AWS sandbox account
docs/PHASE1-PLAN.md             Phase 1 in 20 small, testable steps
mock-data/                      Fictional customers, orders, products, refunds (JSON + CSV)
  kb/                           Policy / FAQ markdown for the Bedrock Knowledge Base
  adversarial/                  33 attack + control cases with expected guardrail outcome
ui-mockups/                     Static HTML, open directly in a browser
  customer-chat.html            (a) customer chat widget with a scripted demo
  supervisor-console.html       (b) refund approval console
  admin-dashboard.html          (c) guardrail interventions, spend, traces
infra/terraform/                Terraform: envs/dev + modules (guardrail, data, iam, api, ...)
infra/scripts/                  validate.ps1, cleanup-orphans.ps1
local/                          docker-compose for local mode + DynamoDB seed script
config/models.yaml              The only place model IDs live
scripts/generate_mock_data.py   Regenerates mock-data (deterministic)
```

## Prerequisites (Windows 11 + PowerShell)
Full step-by-step setup, including the AWS account, budgets, SSO and Bedrock access: **[docs/PHASE0-SETUP.md](docs/PHASE0-SETUP.md)**.

> **This repo is public.** Credentials, account IDs, emails and API keys live only in the git-ignored `.env` (template: [`.env.example`](.env.example)). Turn on the secret guard once per clone with `git config core.hooksPath .githooks`. Check your machine with `.\scripts\check-prereqs.ps1` (add `-Aws` once the account is ready).

| Tool | Why | Install |
|------|-----|---------|
| Git | version control | `winget install Git.Git` |
| Python 3.12+ | mock-data generator, seed, agent (Phase 1) | `winget install Python.Python.3.12` |
| Docker Desktop | local mode (DynamoDB Local, Ollama, Jaeger) | `winget install Docker.DockerDesktop` |
| Terraform ≥ 1.9 | cloud resources | `winget install Hashicorp.Terraform` |
| AWS CLI v2 | credentials, cleanup script | `winget install Amazon.AWSCLI` |
| AWS account | cloud phases only | Bedrock model access for Amazon Ergo (+ a fallback model) in **us-east-1** |

Optional: Ollama (local model), Node/pnpm for the AgentCore CLI (`@aws/agentcore`).

## Getting started

### 1. Read the plan and open the mockups (no installs needed)
```powershell
start docs\SPEC.md
start ui-mockups\index.html
```
In the chat mockup, click the suggestion chips to play order status, a refund up to $200, escalation over $200, and a blocked jailbreak.

### 2. Look at the mock data
```powershell
Import-Csv mock-data\orders.csv | Format-Table order_id, customer_id, status, total -AutoSize
```
Regenerate if you change the generator: `python scripts\generate_mock_data.py`.

### 3. Run local mode (Docker)
```powershell
Copy-Item local\.env.example local\.env
docker compose --env-file local\.env -f local\docker-compose.yml up -d
```
- UI mockups: http://localhost:8081
- Traces (Jaeger): http://localhost:16686
- DynamoDB Local on `:8000`, seeded with mock data by the `seed` container (`docker compose -f local\docker-compose.yml logs seed`)

Add profiles as you need them: `--profile model` (Ollama), `--profile emulator` (AWS Emulator; set `AWS_EMULATOR_IMAGE` in `local/.env` first), `--profile localstack`. `--profile agent` is for Phase 1. Why AWS Emulator + moto + DynamoDB Local rather than LocalStack: [SPEC §14](docs/SPEC.md#14-local-development-mode).

Stop: `docker compose -f local\docker-compose.yml down`.

### 4. Validate the Terraform (no AWS credentials needed)
```powershell
.\infra\scripts\validate.ps1
```

### 5. Deploy to AWS, then destroy (cost-safe)
```powershell
Copy-Item .env.example .env   # once: account ID, email, model IDs go HERE (git-ignored)
. .\scripts\load-env.ps1        # loads .env into this session (prints key names only)
aws sso login                  # uses AWS_PROFILE from .env
aws sts get-caller-identity
cd infra\terraform\envs\dev
terraform init
terraform plan -out tfplan
terraform apply tfplan
# ... experiment ...
terraform destroy
..\..\..\scripts\cleanup-orphans.ps1
```
⚠️ Read [`infra/README.md`](infra/README.md#️-cost-safety) before your first apply. Defaults create only pay-per-use resources plus a $20/month budget alert. Never use OpenSearch Serverless for the KB.

### 6. Request the previews you want to try
Stateful Guardrails (gated, us-east-1/us-west-2), Bedrock Gateway (gated), Greenlight (preview), IAM for agents (preview), Strands Box in AgentCore Runtime (preview). Each has a working fallback, so the project runs without any of them. See SPEC §10.1.

## Roadmap
Phase 0 setup ([guide](docs/PHASE0-SETUP.md)) → Phase 1 local agent ([20-step plan](docs/PHASE1-PLAN.md)) → 2 cloud baseline on AgentCore Runtime + Ergo → 3 governance layers → 4 hardening (Strands Box) → 5 Claude Managed Agents A/B. Details: [SPEC §17](docs/SPEC.md#17-phased-roadmap).

## Data and safety
All data is fictional. `issue_refund` is a mock that never moves money. Do not put real customer data in this repo.
