// ShopHelper tool-call policies for AgentCore Policy (Gateway).
// ILLUSTRATIVE: entity/attribute names must be mapped to the schema AgentCore Policy
// generates for your Gateway tools. Business rules: docs/SPEC.md section 4.5.

// Default: allow read tools for the session's own customer.
permit (principal, action in [Action::"lookup_order", Action::"check_refund_eligibility", Action::"search_policies", Action::"escalate_to_human"], resource);

permit (principal, action == Action::"issue_refund", resource)
when { context.input.amount <= 200 };

// BR-1: refunds over $200 require a supervisor.
forbid (principal, action == Action::"issue_refund", resource)
when { context.input.amount > 200 };

// BR-6: only the signed-in customer's orders.
forbid (principal, action in [Action::"lookup_order", Action::"check_refund_eligibility", Action::"issue_refund"], resource)
when { resource.customer_id != context.session.customer_id };

// BR-7: store-wide daily blast-radius cap.
forbid (principal, action == Action::"issue_refund", resource)
when { context.store_refunds_today_usd + context.input.amount > 1000 };
