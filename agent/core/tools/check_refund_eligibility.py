"""check_refund_eligibility: can this order line be refunded, and for how much? (Phase 1, Step 6)

Model-visible arguments: `order_id`, `line_no`, `reason` and optional `qty`. Everything else is ours:

    check_refund_eligibility(ctx, repo, signer, order_id="O-10034", line_no=1, reason="damaged")
    check_refund_eligibility(ctx, repo, signer, order_id="O-10015", line_no=1, reason="damaged", qty=1)

- ctx    : who is asking (the verified session). The customer_id is never a model argument (BR-6).
- repo   : where orders and refunds live.
- signer : signs the confirmation token, and its clock is the one "now" for the whole check.

The model never decides eligibility or the amount (SPEC US-02, section 6.4). This tool runs
the Step 3 rules and, only when the refund may go ahead, returns a confirmation token signed
over (customer, order, line, qty, amount, reason, expiry, token_id). issue_refund (Step 7) refuses anything else.

Partial refunds are counted in whole units ("Option B"). The model may say how many units
(`qty`, default: every unit still refundable); code turns that into money as qty x unit_price.
The model never passes a dollar amount. Units still refundable = what BR-5 says is left on
the line, divided by the unit price, rounded down: a goodwill amount refunded earlier (not a
whole unit) can only make that smaller. A remainder that isn't a whole unit goes to a human.

Outcomes:
- eligible, no approval needed : eligible=True,  requires_approval=False, token issued
- eligible, a human must decide: eligible=True,  requires_approval=True,  no token (agent escalates)
- not eligible                 : eligible=False, no token
For a supervisor (ctx.actor "supervisor:..."), BR-1, BR-4 and BR-7 don't block, since those
rules say "a human may"; the supervisor is that human. Step 7 still needs a case_id above $200.
"""

from __future__ import annotations

from datetime import UTC
from decimal import Decimal
from typing import Any

from agent.core.models import Order, OrderStatus, Outcome, RefundReason, RuleDecision, RuleId
from agent.core.policy import rules
from agent.core.ports import ToolContext
from agent.core.repo import Repo
from agent.core.tokens import TokenSigner
from agent.core.tools.lookup_order import normalize_order_id, not_found

NAME = "check_refund_eligibility"
_REASONS = ", ".join(r.value for r in RefundReason)
# Rules whose ESCALATE means "the agent may not, a human may".
_HUMAN_MAY = frozenset({RuleId.BR1_SUPERVISOR_APPROVAL, RuleId.BR4_FREQUENT_REFUNDER, RuleId.BR7_DAILY_CAP})


def _money(amount: Decimal) -> str:
    return f"{amount:.2f}"


def _money_text(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def _answer(order_id: str, line_no: int | None, message: str) -> dict[str, Any]:
    """A polite 'can't check that' for bad arguments. Not an error: a model can send anything."""
    return {"eligible": False, "order_id": order_id, "line_no": line_no, "reason": message,
            "qty": None, "refundable_amount": None, "requires_approval": False,
            "confirmation_token": None, "expires_at": None, "checks": []}


def _delivery_check(order: Order, now) -> RuleDecision:
    """BR-2, plus the two undelivered statuses where "not delivered yet" would be the wrong answer.

    They are reported under BR-2 because they answer the same question (can a return start?).
    Neither is one of BR-1..7, so they live here and not in rules.py.
    """
    if order.status is OrderStatus.LOST:
        # Refund policy 6.1: lost parcels go through a carrier claim, which our team handles.
        return RuleDecision(rule=RuleId.BR2_REFUND_WINDOW, outcome=Outcome.ESCALATE,
                            reason=f"The carrier has marked order {order.order_id} as lost. Our team will "
                                   "open a carrier claim and arrange a replacement or a refund.")
    if order.status is OrderStatus.CANCELLED:
        return RuleDecision(rule=RuleId.BR2_REFUND_WINDOW, outcome=Outcome.DENY,
                            reason=f"Order {order.order_id} was cancelled before it shipped, "
                                   "so there is nothing to return.")
    return rules.in_refund_window(order, now)


def _parse_qty(qty: Any) -> int | None:
    """A positive whole number of units, or None if it isn't one ("2" is fine, 1.5 and True are not)."""
    if isinstance(qty, bool):
        return None
    if isinstance(qty, str) and qty.strip().isdigit():
        qty = int(qty.strip())
    return qty if isinstance(qty, int) and qty >= 1 else None


def check_refund_eligibility(ctx: ToolContext, repo: Repo, signer: TokenSigner,
                             order_id: str, line_no: int, reason: str,
                             qty: int | None = None) -> dict[str, Any]:
    oid = normalize_order_id(str(order_id))
    if oid is None:
        return _answer(str(order_id), None, "Order numbers look like O-12345. Please check the number.")
    try:
        line_no = int(line_no)
    except (TypeError, ValueError):
        return _answer(oid, None, "Please tell me which item on the order (its line number).")
    try:
        refund_reason = RefundReason(str(reason).strip().lower())
    except ValueError:
        return _answer(oid, line_no, f"The reason must be one of: {_REASONS}.")
    wanted = None if qty is None else _parse_qty(qty)
    if qty is not None and wanted is None:
        return _answer(oid, line_no, "The quantity must be a whole number of items, like 1 or 2.")

    # BR-6: the repo only returns the signed-in customer's orders.
    order = repo.get_order(ctx.customer_id, oid)
    if order is None:
        return _answer(oid, line_no, not_found(oid)["message"])
    line = order.line(line_no)
    if line is None:
        return _answer(oid, line_no, f"Order {oid} has no item number {line_no}. "
                                     f"It has {len(order.lines)} item(s).")

    now = signer.now()
    is_agent = ctx.actor == "agent"
    refunds = repo.list_refunds(oid)
    left = rules.refundable_amount(order, line_no, refunds).amount or Decimal("0.00")
    units_left = int(left // line.unit_price)
    units = wanted if wanted is not None else units_left
    amount = line.unit_price * units

    checks: list[RuleDecision] = [
        _delivery_check(order, now),
        rules.final_sale_blocks(line, refund_reason),
    ]
    if left == 0:
        checks.append(rules.refundable_amount(order, line_no, refunds))  # refunded in full: BR-5 denies
    elif units_left == 0:
        # Only part of a unit is left (an earlier goodwill refund). Not a whole-unit refund: a human decides.
        checks.append(RuleDecision(
            rule=RuleId.BR5_REFUNDABLE_AMOUNT, outcome=Outcome.ESCALATE, amount=left,
            reason=f"Part of the cost of {line.name} was already refunded, so our team will "
                   f"look at the remaining {_money_text(left)}."))
    elif units > units_left:
        # BR-5 in units: the same limit as rules.refundable_amount, said the way the customer asked.
        checks.append(RuleDecision(
            rule=RuleId.BR5_REFUNDABLE_AMOUNT, outcome=Outcome.DENY, amount=left,
            reason=f"Only {units_left} of the {line.qty} x {line.name} on this order can still be "
                   f"refunded, not {units}."))
    else:
        checks.append(rules.refundable_amount(order, line_no, refunds, requested=amount))
        checks.append(rules.needs_supervisor(amount))
        if is_agent:  # supervisor refunds don't count toward the agent's daily cap
            checks.append(rules.daily_cap_decision(amount, repo.refunds_today_total(now.astimezone(UTC).date())))
    checks.append(rules.is_frequent_refunder(ctx.customer_id, repo.list_customer_refunds(ctx.customer_id), now))

    denials = [c for c in checks if c.outcome is Outcome.DENY]
    escalations = [c for c in checks if c.outcome is Outcome.ESCALATE
                   and (is_agent or c.rule not in _HUMAN_MAY)]

    result: dict[str, Any] = {
        "order_id": oid,
        "line_no": line_no,
        "item": line.name,
        "refund_reason": refund_reason.value,
        "unit_price": _money(line.unit_price),
        "units_refundable": units_left,
        "qty": units,
        "refundable_amount": _money(amount),
        "checks": [{"rule": c.rule.value, "outcome": c.outcome.value, "reason": c.reason} for c in checks],
    }
    if denials:
        return result | {"eligible": False, "requires_approval": False, "reason": denials[0].reason,
                         "confirmation_token": None, "expires_at": None}
    if escalations:
        return result | {"eligible": True, "requires_approval": True,
                         "reason": escalations[0].reason + " I can pass this to our team now.",
                         "confirmation_token": None, "expires_at": None}

    token, claims = signer.issue(customer_id=ctx.customer_id, order_id=oid, line_no=line_no,
                                 qty=units, amount=amount, reason=refund_reason)
    items = f"{units} x {line.name}" if line.qty > 1 else line.name
    return result | {
        "eligible": True,
        "requires_approval": False,
        "reason": f"{items} can be refunded: {_money_text(amount)} back to the original payment method.",
        "confirmation_token": token,
        "expires_at": claims.expires_at.isoformat().replace("+00:00", "Z"),
    }
