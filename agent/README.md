# agent/ (Phase 1, not implemented yet)

Planned layout (see `docs/SPEC.md` §7):
```
core/ports.py        AgentRuntime protocol, ToolContext, TurnEvent
core/tools/          lookup_order, check_refund_eligibility, issue_refund (mock), escalate_to_human, search_policies
core/policy/         business rules BR-1..BR-7 (pure functions, unit-tested)
core/guardrails/     GuardrailPipeline (Bedrock ApplyGuardrail / InvokeGuardrailChecks / local fallback)
adapters/strands_agentcore/   Strands Agents + Amazon Ergo on AgentCore Runtime
adapters/claude_managed/      Claude Managed Agents for Amazon Bedrock (Phase 5)
adapters/local/               Strands + Ollama / scripted mock model
Dockerfile                    used by local/docker-compose.yml (profile "agent") and AgentCore Runtime
```
