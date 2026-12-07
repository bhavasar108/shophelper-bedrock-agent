# ShopHelper: notes for Claude

A learning project for AWS Bedrock. It is a guarded customer-support and refund agent. Start with [docs/SPEC.md](docs/SPEC.md), then [docs/PHASE1-PLAN.md](docs/PHASE1-PLAN.md).

## Rules
- **No commits or pushes without review.** Leave changes uncommitted. At the end of a step, list the changed files from `git status` for the user to review. Commit only when the user says to commit that change.
- **This repo is public. Secrets go only in `.env`.** That covers credentials, AWS account IDs, emails, model and guardrail IDs, and API keys. They go in the git-ignored repo-root `.env`, with a blank placeholder in `.env.example`. Never put them in code, docs, `*.tfvars` or commit messages, and never echo them in chat. Load them with `. .\scripts\load-env.ps1`; Terraform reads them as `TF_VAR_*`. `.githooks/pre-commit` enforces this (`git config core.hooksPath .githooks`).

## How we work
- Go through `docs/PHASE1-PLAN.md` **one step at a time**. Build the step, run its tests, then report:
  - what was built and the concepts behind it
  - "try it" commands
  - the changed files
- Then stop. Start the next step only when the user asks.
- Keep the plan doc in step with reality: real IDs from `mock-data/`, actual test counts.
- Dependencies are added to `pyproject.toml` in the step that first needs them, not before.

## Conventions
- Python 3.12. Activate the venv with `.\.venv\Scripts\Activate.ps1`, then run the tests with `pytest`.
- Money is `Decimal`. JSON is loaded with `parse_float=Decimal`. Money math is done in tools and code, never by the model.
- Pydantic v2 models are frozen and use `extra="forbid"`; they live in `agent/core/models.py`.
- `customer_id` comes from the session (ToolContext), never from model output.
- Mock data is generated deterministically by `scripts/generate_mock_data.py`. Fix the generator rather than hand-editing the JSON. `agent/core/data_loader.py` validates all mock data, including cross-file references.
- Model IDs live only in `config/models.yaml` and `.env`.
