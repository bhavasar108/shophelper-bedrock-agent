# Phase 0: set up your machine and AWS account

Do this once, before [Phase 1](PHASE1-PLAN.md). It installs everything ShopHelper needs and prepares a safe AWS sandbox account. Steps are in order, and each one ends with a **check** command so you know it worked.

When you finish, run the checker. Everything it lists should be `OK`.

```powershell
.\scripts\check-prereqs.ps1
```

Commands are for **Windows 11 + PowerShell**. Run installs from a normal (not admin) PowerShell unless a step says otherwise. Open a **new** PowerShell window after each install so `PATH` updates.

---

## What you need, and when

You don't need everything on day one. The AWS account isn't needed until Phase 2, except for one optional check in Phase 1 Step 16.

| # | Item | Needed from | Why | Install |
|---|------|-------------|-----|---------|
| 0.1 | Hardware + Windows features | Phase 1 | Docker needs virtualization; Ollama needs RAM | see below |
| 0.2 | Git | Phase 1 | version control, one commit per step | `winget install --id Git.Git -e` |
| 0.3 | Python 3.12 | Phase 1 | agent, tools, tests, seed script | `winget install --id Python.Python.3.12 -e` |
| 0.4 | VS Code (+ extensions) | Phase 1 (optional) | editor | `winget install --id Microsoft.VisualStudioCode -e` |
| 0.5 | WSL 2 + Docker Desktop | Phase 1 Step 9 | DynamoDB Local, AWS Emulator, Jaeger, UI | `wsl --install`, then `winget install --id Docker.DockerDesktop -e` |
| 0.6 | Ollama + a local model | Phase 1 Step 12 | local stand-in for Amazon Ergo | `winget install --id Ollama.Ollama -e` |
| 0.7 | Terraform ≥ 1.9 (+ tflint, checkov) | Phase 2 (validate in Phase 0) | create and destroy cloud resources | `winget install --id Hashicorp.Terraform -e` |
| 0.8 | AWS CLI v2 | Phase 1 Step 16 (optional), Phase 2 | sign-in, Bedrock checks, cleanup script | `winget install --id Amazon.AWSCLI -e` |
| 0.9 | Node.js LTS | Phase 2 (only if you use the AgentCore CLI) | AgentCore CLI / starter toolkit | `winget install --id OpenJS.NodeJS.LTS -e` |
| 0.10–0.17 | AWS account, sandbox user, budgets, Bedrock access, previews | Phase 2 | the cloud phases | see Part B |

---

## Part A: Local software

### 0.1 Hardware and Windows features
| | Minimum | Recommended |
|---|---|---|
| RAM | 16 GB | 32 GB (Docker + an 8B local model together use about 10–12 GB) |
| Free disk | 30 GB | 50 GB (Docker images ≈ 5 GB, `qwen3:8b` ≈ 5 GB, Python env ≈ 2 GB) |
| CPU | 4 cores, virtualization **enabled in BIOS/UEFI** | 8 cores |
| GPU | not required | an NVIDIA GPU makes the local model about 5–10× faster |

**Check:**
```powershell
Get-ComputerInfo -Property CsTotalPhysicalMemory, HyperVRequirementVirtualizationFirmwareEnabled
```
If `HyperVRequirementVirtualizationFirmwareEnabled` is `False`, enable virtualization (Intel VT-x or AMD-V/SVM) in your BIOS/UEFI settings before step 0.5. If it's empty and Hyper-V or WSL is already running, that's fine.

### 0.2 Git
```powershell
winget install --id Git.Git -e
```
Then, in a **new** window:
```powershell
git config --global user.name "Your Name"
```
```powershell
git config --global user.email "you@example.com"
```
```powershell
git config --global core.autocrlf true
```
**Check:** `git --version` prints 2.4x or later.

### 0.3 Python 3.12
```powershell
winget install --id Python.Python.3.12 -e
```
**Check**, in a new window:
```powershell
py -3.12 --version
```
You create the project's virtual environment in Phase 1 Step 1, not here.

### 0.4 VS Code (optional, recommended)
```powershell
winget install --id Microsoft.VisualStudioCode -e
```
Useful extensions:
```powershell
code --install-extension ms-python.python
```
```powershell
code --install-extension ms-azuretools.vscode-docker
```
```powershell
code --install-extension hashicorp.terraform
```
**Check:** `code --version`.

### 0.5 WSL 2 and Docker Desktop
1. Install WSL 2. This needs an **admin** PowerShell and a restart:
   ```powershell
   wsl --install
   ```
2. After restarting, install Docker Desktop:
   ```powershell
   winget install --id Docker.DockerDesktop -e
   ```
3. Start Docker Desktop. In **Settings → General**, keep "Use the WSL 2 based engine" ticked. If your machine has 16 GB of RAM, limit WSL's memory by creating `%UserProfile%\.wslconfig` with:
   ```
   [wsl2]
   memory=8GB
   ```

**Check:**
```powershell
docker run --rm hello-world
```
```powershell
docker compose version
```

### 0.6 Ollama and a local model
ShopHelper's real model, Amazon Ergo, is far too large for a laptop, so local mode uses a small open model. There are two ways to run it:

| Option | When to use | How |
|---|---|---|
| **A. Native Windows app** (recommended) | Always, and especially if you have an NVIDIA GPU (native Ollama uses it directly) | `winget install --id Ollama.Ollama -e` |
| B. Docker container | You'd rather install nothing else; CPU only on most Windows setups | `docker compose --env-file local\.env -f local\docker-compose.yml --profile model up -d` |

With option A, pull the model and try it:
```powershell
ollama pull qwen3:8b
```
```powershell
ollama run qwen3:8b "Reply with the word ready"
```
**CPU-only laptops** (no NVIDIA GPU), or 16 GB of RAM: use the small **non-thinking instruct** model instead:
```powershell
ollama pull qwen3:4b-instruct
```
Then set `OLLAMA_MODEL=qwen3:4b-instruct` in `local\.env`. Avoid plain `qwen3:4b` for the agent: it always writes a long "thinking" section first, even with thinking turned off.

Measured on a Dell Vostro 3530 (Core i3-1305U, 32 GB, CPU only, Ollama 0.40.21):

| Test | `qwen3:4b` (thinking) | `qwen3:4b-instruct` |
|---|---|---|
| One-word reply | 30–57 s | 7 s (about 10 tokens/s) |
| Tool call (`lookup_order`) | not tested | correct call in 18 s |

Expect roughly 15–40 s per agent turn on a machine like this. The automated tests use the scripted model, so they stay fast.

With option A, containers reach Ollama at `http://host.docker.internal:11434`, so `config/models.yaml` needs `OLLAMA_HOST` set to that instead of `http://ollama:11434`. Phase 1 Step 12 wires this up.

**Check:**
```powershell
curl.exe -s http://localhost:11434/api/tags
```
This lists `qwen3:8b`.

### 0.7 Terraform (+ linters)
```powershell
winget install --id Hashicorp.Terraform -e
```
Optional linters, used by `infra\scripts\validate.ps1` when present:
```powershell
winget install --id TerraformLinters.tflint -e
```
```powershell
py -3.12 -m pip install --user checkov
```
**Check:**
```powershell
terraform -version
```
```powershell
.\infra\scripts\validate.ps1
```
`validate.ps1` needs no AWS credentials. Running it now finishes the Phase 0 deliverable, `terraform validate` passing.

### 0.8 AWS CLI v2
```powershell
winget install --id Amazon.AWSCLI -e
```
**Check:** `aws --version` prints `aws-cli/2.x`. You configure sign-in in step 0.13.

### 0.9 Node.js LTS (Phase 2, optional)
Only needed if you use the Node-based AgentCore CLI (`@aws/agentcore`) for deploying to AgentCore Runtime. The Python route (`pip install bedrock-agentcore-starter-toolkit`) is the alternative, installed into the project venv in Phase 2. ❓ Check the AgentCore docs for which one is current when you get to Phase 2.
```powershell
winget install --id OpenJS.NodeJS.LTS -e
```
**Check:** `node --version`.

### Prepare the repo
```powershell
cd C:\Sumithra\shophelper-bedrock-agent
```
Create your private settings file. It's git-ignored, and it's the **only** place for credentials, account IDs and personal values (see "Where secrets live" below):
```powershell
Copy-Item .env.example .env
```
Turn on the secret guard. It blocks any commit that contains an AWS key, an account-ID ARN, a portal URL or any value from your `.env`:
```powershell
git config core.hooksPath .githooks
```
Local-mode Docker settings (no secrets) go in a second file:
```powershell
Copy-Item local\.env.example local\.env
```
```powershell
docker compose --env-file local\.env -f local\docker-compose.yml up -d
```
**Check:**
- http://localhost:8081 shows the UI mockups.
- http://localhost:16686 shows Jaeger.
- `docker compose -f local\docker-compose.yml logs seed` ends with the tables loaded.

Stop it with:
```powershell
docker compose -f local\docker-compose.yml down
```

### Where secrets live
The repository is **public**, so personal values never go into a tracked file.

| Value | Goes in | Never in |
|---|---|---|
| AWS profile name, region, **account ID**, SSO portal URL | `.env` (`AWS_PROFILE`, `AWS_REGION`, `AWS_ACCOUNT_ID`, `AWS_SSO_START_URL`) | code, docs, `*.tfvars`, commit messages |
| Model IDs, guardrail ID | `.env` (`ERGO_MODEL_ID`, `FALLBACK_MODEL_ID`, `GUARDRAIL_ID`) | `config/models.yaml` (it only references `${ERGO_MODEL_ID}`) |
| App secrets (refund-token HMAC key, dev JWT key), third-party API keys | `.env` (`REFUND_TOKEN_SECRET`, `DEV_JWT_SECRET`, `LAKERA_API_KEY`) | anywhere else; in the cloud they move to Secrets Manager (SPEC §11) |
| Terraform personal inputs (email, owner, allowed account) | `.env` as `TF_VAR_budget_email`, `TF_VAR_owner`, `TF_VAR_allowed_account_ids` | `terraform.tfvars` (keep that for non-secret switches only) |
| AWS access keys | **nowhere**: use SSO (`aws sso login`). Keys go in `.env` only as a last resort | anywhere |

Load `.env` into your PowerShell session before using the AWS CLI or Terraform. It prints only the key names, never the values:
```powershell
. .\scripts\load-env.ps1
```
With `TF_VAR_allowed_account_ids` set, Terraform refuses to touch any other AWS account.

---

## Part B: AWS account (sandbox)

Use a **separate sandbox account**, not a work or production account. Everything ShopHelper creates is pay-per-use, and the budget alarms below catch mistakes early.

> You do the sign-up, payment details, MFA and passwords yourself. Never paste keys or passwords into chats, files or the repo.

### 0.10 Create the account
Sign up at https://aws.amazon.com/ ("Create an AWS Account"). Choose the **Basic (free)** support plan.

### 0.11 Secure the root user
1. Sign in as root → **IAM → Security recommendations → Assign MFA** (an authenticator app or a passkey).
2. Don't create root access keys.
3. From now on, use the root user only for billing settings.

### 0.12 Billing guardrails (do this before anything else)
1. **Billing → Account → IAM user and role access to Billing information → Activate.**
2. **Budgets → Create budget → Monthly cost budget, $20.** Add alerts at 50%, 80% and 100% (actual) and 100% (forecasted) to your email. Terraform adds a second budget later; this one protects you before Terraform exists.
3. **Cost Anomaly Detection → Create monitor** (AWS services, individual alert to your email).
4. **Billing preferences → Free Tier usage alerts → on.**

### 0.13 A daily-use admin user with IAM Identity Center + CLI SSO
1. Choose **us-east-1 (N. Virginia)** in the console's region picker and keep it there. ShopHelper's previews are there, and `terraform.tfvars.example` uses it.
2. **IAM Identity Center → Enable.** Create a user for yourself, then a **permission set** (`AdministratorAccess` is fine for a personal sandbox). Assign the user plus permission set to this account.
3. Accept the invitation email, set a password and register MFA.
4. Configure the CLI. It opens a browser for you to sign in:
   ```powershell
   aws configure sso --profile shophelper-dev
   ```
   Use the **AWS access portal URL** from the Identity Center dashboard, region `us-east-1`, and output `json`.
5. Day to day, sign in and select the profile:
   ```powershell
   aws sso login --profile shophelper-dev
   ```
   ```powershell
   $env:AWS_PROFILE = "shophelper-dev"
   ```

6. Copy the 12-digit account ID (top right of the console) into `.env` as `AWS_ACCOUNT_ID`, and the portal URL as `AWS_SSO_START_URL`. Fill in `TF_VAR_budget_email` and `TF_VAR_owner` too.

**Check:**
```powershell
. .\scripts\load-env.ps1
```
```powershell
aws sts get-caller-identity
```
This shows your account ID and an `AWSReservedSSO_...` role, **not** `root`. Don't paste this output into chats, issues or commits.

### 0.14 Amazon Bedrock: find Ergo and a fallback model
1. Console → **Amazon Bedrock → Model catalog**. Find **Amazon Ergo** and copy its **model ID** (or inference profile ID). ❓ This ID isn't confirmed anywhere in the spec yet (SPEC §18, question 1).
2. Pick one **fallback** tool-capable model, for example an Amazon Nova or a Claude model. Some providers ask for a one-time use-case form the first time you use them.
3. Put both IDs in `.env` (`ERGO_MODEL_ID`, `FALLBACK_MODEL_ID`). `config/models.yaml` and Terraform read them from there.

**Check:** this lists Amazon models, and Ergo should be among them:
```powershell
aws bedrock list-foundation-models --by-provider amazon --query "modelSummaries[].modelId" --output table
```
Then send one tiny test message to Ergo (it costs a fraction of a cent):
```powershell
aws bedrock-runtime converse --model-id <ERGO_MODEL_ID> --messages '[{\"role\":\"user\",\"content\":[{\"text\":\"Reply with: ready\"}]}]'
```

### 0.15 Request the previews (they can take days)
Request these now so they're ready by Phase 3. Each one has a fallback, so nothing blocks you if access is slow or refused (SPEC §10.1).

| Preview | Used for | Where to request |
|---|---|---|
| Bedrock **Stateful Guardrails** (gated) | multi-turn checks, L2 | link on the AWS announcement / Bedrock Guardrails console |
| **Bedrock Gateway** (gated) | spend caps per user/role, L7 | link on the AWS announcement |
| **AWS Greenlight** (preview) | plain-language rules → Cedar, L5 | AWS Greenlight preview page |
| **IAM for agents** (preview) | verifiable agent identity, L6 | IAM console / announcement |
| **Strands Box in AgentCore Runtime** (preview) | sandbox hardening, Phase 4 | AgentCore docs |
| **Claude Managed Agents for Amazon Bedrock** (preview) | Phase 5 A/B | Bedrock console / announcement |

Third-party guardrail (Phase 3, L4): create a free developer account with one vendor, for example Lakera, when you get there. That's SPEC §18, question 10.

### 0.16 Optional: real Bedrock Guardrails for Phase 1 Step 16
To compare the local guardrail pipeline with the real thing, create one guardrail by hand: **Bedrock → Guardrails → Create**, with content filters, PII and one denied topic. Put its ID and version in `.env` (`GUARDRAIL_ID`, `GUARDRAIL_VERSION`) for `GUARDRAIL_MODE=aws`. Delete it after Step 16, or let Terraform own it from Phase 2.

### 0.17 What the cloud parts cost
| Item | Cost |
|---|---|
| Account, IAM Identity Center, budgets, anomaly detection | free |
| Bedrock test call above | < $0.01 |
| A manual guardrail (0.16), a few hundred test calls | cents |
| Phase 2 stack while deployed (pay-per-use, idle ≈ $0) | a few dollars per study session; `terraform destroy` afterwards |

---

## Done when
- [ ] `.\scripts\check-prereqs.ps1` shows `OK` for every local tool, `.env` and the secret-guard hook.
- [ ] `docker run --rm hello-world` works, and the local compose stack starts.
- [ ] `ollama run qwen3:8b` (or your smaller model) answers.
- [ ] `.\infra\scripts\validate.ps1` passes.
- [ ] *(cloud, by Phase 2)* `.\scripts\check-prereqs.ps1 -Aws` shows your SSO role, not root, and "Account matches .env"; budgets and anomaly alerts are on; the Ergo test call works; previews are requested.

Next: [Phase 1, Step 1](PHASE1-PLAN.md#step-1-project-skeleton-and-test-runner).
