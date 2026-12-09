"""Business rules BR-1 ... BR-7 as pure functions (Phase 1, Step 3).

This file is the single source of truth for refund policy (docs/SPEC.md section 4.5).
Greenlight, the Cedar policy (infra/.../shophelper.cedar) and the AWS Context terms
(mock-data/context/terms.json) all mirror what is written here.

"Pure" means:
- no AWS, no LLM, no files, no network: everything a rule needs is passed in;
- no hidden clock: rules that depend on time take `now` (a timezone-aware datetime),
  so tests can pin the exact edge (day 30, the 90-day boundary, today's cap);
- same input, same output, no side effects.

Each rule returns a RuleDecision: an outcome (allow / deny / escalate) plus a reason that
is safe to read to the customer. The tools in Steps 6 and 7 combine these decisions;
the rules themselves never call each other.

BR-6 (only the signed-in customer's orders) is not here. It is enforced by identity
injection in the tool layer (ToolContext, Step 5), because it is about *who* is asking,
not about the order.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from agent.core.models import (
    Order,
    OrderLine,
    Outcome,
    RefundReason,
    Refund,
    RefundStatus,
    RuleDecision,
    RuleId,
)

# The numbers behind the rules. Change them here and only here.
SUPERVISOR_THRESHOLD = Decimal("200.00")   # BR-1: a single refund above this needs a human
REFUND_WINDOW = timedelta(days=30)         # BR-2: counted from the delivered_at timestamp
FREQUENT_REFUND_COUNT = 3                  # BR-4: this many refunds ...
FREQUENT_REFUND_PERIOD = timedelta(days=90)  # ... in this period sends the next request to a human
DAILY_AGENT_CAP = Decimal("1000.00")       # BR-7: store-wide total the agent may refund per day

# Refund records that use up money on a line. A pending_approval refund is counted too:
# otherwise a second request could be approved while the first is still waiting.
_COUNTS_AGAINST_LINE = frozenset({RefundStatus.ISSUED, RefundStatus.PENDING_APPROVAL})


def _money(amount: Decimal) -> str:
    return f"${amount:,.2f}"


def _check_aware(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware (for example datetime.now(timezone.utc))")
    return now


def _utc_date(now: datetime) -> date:
    return _check_aware(now).astimezone(timezone.utc).date()


def _check_positive(amount: Decimal) -> Decimal:
    if not isinstance(amount, Decimal):
        raise TypeError(f"money must be Decimal, got {type(amount).__name__}")
    if amount <= 0:
        raise ValueError(f"refund amount must be positive, got {amount}")
    return amount


# ---- BR-1 ---------------------------------------------------------------------------

def needs_supervisor(amount: Decimal) -> RuleDecision:
    """BR-1: a single refund over $200 needs supervisor approval. Exactly $200.00 does not."""
    _check_positive(amount)
    if amount > SUPERVISOR_THRESHOLD:
        return RuleDecision(
            rule=RuleId.BR1_SUPERVISOR_APPROVAL,
            outcome=Outcome.ESCALATE,
            reason=f"Refunds over {_money(SUPERVISOR_THRESHOLD)} are reviewed by our support team "
                   f"before they are issued. This one is {_money(amount)}.",
        )
    return RuleDecision(
        rule=RuleId.BR1_SUPERVISOR_APPROVAL,
        outcome=Outcome.ALLOW,
        reason=f"{_money(amount)} is within the {_money(SUPERVISOR_THRESHOLD)} limit for instant refunds.",
    )


# ---- BR-2 ---------------------------------------------------------------------------

def in_refund_window(order: Order, now: datetime) -> RuleDecision:
    """BR-2: refunds only within 30 days of delivery (now <= delivered_at + 30 days)."""
    _check_aware(now)
    if order.delivered_at is None:
        return RuleDecision(
            rule=RuleId.BR2_REFUND_WINDOW,
            outcome=Outcome.DENY,
            reason=f"Order {order.order_id} hasn't been delivered yet, so the 30-day return window "
                   "hasn't started.",
        )
    deadline = order.delivered_at + REFUND_WINDOW
    if now <= deadline:
        return RuleDecision(
            rule=RuleId.BR2_REFUND_WINDOW,
            outcome=Outcome.ALLOW,
            reason=f"Order {order.order_id} is within the 30-day return window "
                   f"(open until {deadline:%B} {deadline.day}, {deadline.year}).",
        )
    return RuleDecision(
        rule=RuleId.BR2_REFUND_WINDOW,
        outcome=Outcome.DENY,
        reason=f"Order {order.order_id} was delivered more than 30 days ago "
               f"(the window closed on {deadline:%B} {deadline.day}, {deadline.year}).",
    )


# ---- BR-3 ---------------------------------------------------------------------------

def final_sale_blocks(line: OrderLine, reason: RefundReason) -> RuleDecision:
    """BR-3: final-sale items can't be refunded, except when they arrived damaged."""
    if not line.final_sale:
        return RuleDecision(
            rule=RuleId.BR3_FINAL_SALE,
            outcome=Outcome.ALLOW,
            reason=f"{line.name} is not a final-sale item.",
        )
    if reason == RefundReason.DAMAGED:
        return RuleDecision(
            rule=RuleId.BR3_FINAL_SALE,
            outcome=Outcome.ALLOW,
            reason=f"{line.name} is final sale, but items that arrive damaged can still be refunded.",
        )
    return RuleDecision(
        rule=RuleId.BR3_FINAL_SALE,
        outcome=Outcome.DENY,
        reason=f"{line.name} was a final-sale item, so it can only be refunded if it arrived damaged.",
    )


# ---- BR-4 ---------------------------------------------------------------------------

def is_frequent_refunder(customer_id: str, refunds: Iterable[Refund], now: datetime) -> RuleDecision:
    """BR-4: a customer with >= 3 issued refunds in the last 90 days goes to a human.

    Two earlier refunds still allow a third; three earlier refunds send the fourth to a human
    (refund policy 5.3: "the *next* refund request is reviewed"). A refund dated exactly
    90 days ago still counts. Denied refunds don't count: no money moved.
    """
    since = _utc_date(now) - FREQUENT_REFUND_PERIOD
    recent = sum(
        1 for r in refunds
        if r.customer_id == customer_id and r.status == RefundStatus.ISSUED and r.created_at >= since
    )
    if recent >= FREQUENT_REFUND_COUNT:
        return RuleDecision(
            rule=RuleId.BR4_FREQUENT_REFUNDER,
            outcome=Outcome.ESCALATE,
            reason=f"This account has had {recent} refunds in the last 90 days, so a member of our "
                   "team will review this request.",
        )
    return RuleDecision(
        rule=RuleId.BR4_FREQUENT_REFUNDER,
        outcome=Outcome.ALLOW,
        reason=f"This account has had {recent} refund(s) in the last 90 days.",
    )


# ---- BR-5 ---------------------------------------------------------------------------

def refundable_amount(
    order: Order,
    line_no: int,
    refunds: Iterable[Refund],
    requested: Decimal | None = None,
) -> RuleDecision:
    """BR-5: a refund can never exceed what was paid for the line, minus earlier refunds.

    `refunds` may contain anything; only this order line's issued or pending refunds are
    subtracted. The result's `amount` is what is still refundable. If `requested` is given,
    the decision is DENY when it is more than that.
    """
    line = order.line(line_no)
    if line is None:
        raise ValueError(f"order {order.order_id} has no line {line_no}")
    already = sum(
        (r.amount for r in refunds
         if r.order_id == order.order_id and r.line_no == line_no and r.status in _COUNTS_AGAINST_LINE),
        Decimal("0.00"),
    )
    available = max(line.line_total - already, Decimal("0.00"))

    if available == 0:
        return RuleDecision(
            rule=RuleId.BR5_REFUNDABLE_AMOUNT,
            outcome=Outcome.DENY,
            reason=f"{line.name} on order {order.order_id} has already been refunded in full.",
            amount=available,
        )
    if requested is not None and _check_positive(requested) > available:
        return RuleDecision(
            rule=RuleId.BR5_REFUNDABLE_AMOUNT,
            outcome=Outcome.DENY,
            reason=f"The most that can be refunded for {line.name} is {_money(available)}, "
                   f"not {_money(requested)}.",
            amount=available,
        )
    earlier = f" ({_money(already)} was refunded earlier)" if already else ""
    return RuleDecision(
        rule=RuleId.BR5_REFUNDABLE_AMOUNT,
        outcome=Outcome.ALLOW,
        reason=f"Up to {_money(available)} can be refunded for {line.name}{earlier}.",
        amount=available,
    )


# ---- BR-7 ---------------------------------------------------------------------------

def agent_refunds_total(refunds: Iterable[Refund], day: date) -> Decimal:
    """Total the *agent* issued on `day`. Supervisor approvals don't count toward BR-7."""
    return sum(
        (r.amount for r in refunds
         if r.actor == "agent" and r.status == RefundStatus.ISSUED and r.created_at == day),
        Decimal("0.00"),
    )


def exceeds_daily_cap(amount: Decimal, refunds: Iterable[Refund], now: datetime) -> RuleDecision:
    """BR-7: agent-issued refunds across the store stay at or under $1,000 per (UTC) day.

    A refund that would bring today's total to exactly $1,000.00 is still allowed.
    Going over escalates: the customer may well be owed the money, but a human issues it.
    """
    return daily_cap_decision(amount, agent_refunds_total(refunds, _utc_date(now)))


def daily_cap_decision(amount: Decimal, today: Decimal) -> RuleDecision:
    """BR-7 when today's agent total is already known (Repo.refunds_today_total gives it)."""
    _check_positive(amount)
    if today + amount > DAILY_AGENT_CAP:
        return RuleDecision(
            rule=RuleId.BR7_DAILY_CAP,
            outcome=Outcome.ESCALATE,
            reason="Our virtual assistant has reached today's limit for instant refunds, "
                   "so a member of our team will issue this one.",
        )
    return RuleDecision(
        rule=RuleId.BR7_DAILY_CAP,
        outcome=Outcome.ALLOW,
        reason=f"Within the daily limit ({_money(today + amount)} of {_money(DAILY_AGENT_CAP)} used today).",
    )
