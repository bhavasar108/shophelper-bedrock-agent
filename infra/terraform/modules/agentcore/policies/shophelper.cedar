// ShopHelper tool-call policies for AgentCore Policy (Gateway).
// ILLUSTRATIVE: entity/attribute names must be mapped to the schema AgentCore Policy
// generates for your Gateway tools. Business rules: docs/SPEC.md section 4.5.

// Default: allow read tools for the session's own customer.
permit (principal, action in [Action::"lookup_order", Action::"check_refund_eligibility", Action::"search_policies", Action::"escalate_to_human"], resource);

// Two callers reach Gateway (SPEC 6.1): the agent (workload identity, from Runtime)
// and supervisors (Cognito staff token, from the cases Lambda). Customers never do.
forbid (principal in AgentCore::Group::"customer", action, resource);

permit (principal, action == Action::"issue_refund", resource)
when { context.input.amount <= 200 };

// BR-1: refunds over $200 only by a supervisor, for an open escalation case.
permit (principal in AgentCore::Group::"supervisor", action == Action::"issue_refund", resource)
when { context.input.amount > 200 && context.input has case_id };

forbid (principal is AgentCore::Agent, action == Action::"issue_refund", resource)
when { context.input.amount > 200 };

// BR-6: the agent may only touch the signed-in customer's orders.
forbid (principal is AgentCore::Agent, action in [Action::"lookup_order", Action::"check_refund_eligibility", Action::"issue_refund"], resource)
when { resource.customer_id != context.session.customer_id };

// BR-7: daily cap on agent-issued refunds (supervisor approvals are not counted).
forbid (principal is AgentCore::Agent, action == Action::"issue_refund", resource)
when { context.store_refunds_today_usd + context.input.amount > 1000 };
