"""issue_refund (mocked): the last line of defence before "money" moves (Phase 1, Step 7; SPEC 5.2).

Model-visible arguments: `order_id`, `line_no`, `amount`, `confirmation_token`.
`case_id` is only for a supervisor approving an escalation (the cases API in Step 18).

    issue_refund(ctx, repo, signer, order_id="O-10034", line_no=1, amount="64.00",
                 confirmation_token="st1....")

No money moves: it writes a Refund record and an audit line. Everything above it (the
prompt, Greenlight, Cedar, the guardrails) may fail; these checks must hold anyway:

1. The token is genuine, unexpired, and for exactly this customer, order, line and amount.
   So the model can't make up an amount or skip check_refund_eligibility.
2. The same token twice returns the first refund and writes nothing (US-03: idempotent).
3. BR-1: the agent never refunds over $200. A supervisor may, only under an open case for
   this customer and order (the Cedar rule in SPEC 10.3).
4. BR-7: the agent's daily cap, checked here and again by the repo at write time.
5. BR-5: never more than is left on the line, checked by the repo at write time, under
   the same lock as the write, so two racing refunds can't both get through.
Every call, allowed or refused, writes an audit line. A refused call means something
upstream tried; that is worth a look (SPEC 13 alarms).
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC
from decimal import Decimal, InvalidOperation
from typing import Any

from agent.core.models import CaseStatus, Refund, RefundStatus
from agent.core.policy import rules
from agent.core.ports import ToolContext
from agent.core.repo import ConflictError, DailyCapError, OverRefundError, Repo
from agent.core.tokens import TokenClaims, TokenError, TokenErrorCode, TokenSigner
from agent.core.tools.audit import audit
from agent.core.tools.lookup_order import normalize_order_id, not_found

NAME = "issue_refund"
REFUND_TIME = "5-7 business days"

_TOKEN_MESSAGES = {
    TokenErrorCode.MALFORMED: "This refund hasn't been approved by the eligibility check. "
                              "Please run check_refund_eligibility first.",
    TokenErrorCode.BAD_SIGNATURE: "This refund hasn't been approved by the eligibility check. "
                                  "Please run check_refund_eligibility first.",
    TokenErrorCode.EXPIRED: "The approval for this refund has expired. Please check eligibility again.",
    TokenErrorCode.MISMATCH: "This refund doesn't match what the eligibility check approved "
                             "(the order, item or amount is different). Please check eligibility again.",
}


def parse_amount(raw: Any) -> Decimal | None:
    """Dollars and cents as Decimal, or None. Floats are read through str(), so 64.0 is 64.00."""
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = Decimal(str(raw).strip().lstrip("$"))
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or value <= 0 or value != value.quantize(Decimal("0.01")):
        return None
    return value.quantize(Decimal("0.01"))


def refund_id_for(token_id: str) -> str:
    """The same token always gives the same refund_id. In DynamoDB that makes the
    idempotency check a plain attribute_not_exists(refund_id) condition."""
    digest = hashlib.sha256(token_id.encode("ascii")).digest()
    return "RF-" + base64.b32encode(digest).decode("ascii")[:8]


def _refused(message: str, next_step: str | None = None) -> dict[str, Any]:
    return {"refunded": False, "reason": message, "next_step": next_step}


def _done(refund: Refund, duplicate: bool) -> dict[str, Any]:
    note = "This refund was already issued; nothing new was refunded. " if duplicate else ""
    return {
        "refunded": True,
        "duplicate": duplicate,
        "refund_id": refund.refund_id,
        "order_id": refund.order_id,
        "line_no": refund.line_no,
        "qty": refund.qty,
        "amount": f"{refund.amount:.2f}",
        "message": f"{note}Refund {refund.refund_id}: ${refund.amount:,.2f} back to the original "
                   f"payment method. It takes {REFUND_TIME} to show up.",
    }


def issue_refund(ctx: ToolContext, repo: Repo, signer: TokenSigner, order_id: str, line_no: int,
                 amount: Any, confirmation_token: str, case_id: str | None = None) -> dict[str, Any]:
    now = signer.now()
    oid = normalize_order_id(str(order_id)) or str(order_id)[:20]
    target = f"{oid}#{line_no}"

    def refuse(message: str, next_step: str | None = None, detail: str = "") -> dict[str, Any]:
        audit(repo, ctx, now, NAME, target, "deny", detail or message)
        return _refused(message, next_step)

    if normalize_order_id(str(order_id)) is None:
        return refuse("Order numbers look like O-12345. Please check the number.")
    try:
        line_no = int(line_no)
    except (TypeError, ValueError):
        return refuse("Please say which item on the order (its line number).")
    value = parse_amount(amount)
    if value is None:
        return refuse("The amount must be a positive number of dollars and cents, like 64.00.")

    # 1. The ticket. Nothing below runs for a refund the rules didn't approve.
    try:
        claims: TokenClaims = signer.verify(str(confirmation_token or ""), customer_id=ctx.customer_id,
                                            order_id=oid, line_no=line_no, amount=value)
    except TokenError as e:
        return refuse(_TOKEN_MESSAGES[e.code], "check_refund_eligibility", f"token {e.code}")

    # BR-6 again: the token names this customer, and the order must still be theirs.
    order = repo.get_order(ctx.customer_id, oid)
    if order is None:
        return refuse(not_found(oid)["message"])

    # 2. Idempotent: the same token returns the refund it already paid for.
    for r in repo.list_refunds(oid):
        if r.idempotency_key == claims.token_id and r.status is RefundStatus.ISSUED:
            audit(repo, ctx, now, NAME, target, "duplicate", f"same token as {r.refund_id}")
            return _done(r, duplicate=True)

    # 3. BR-1, and who may approve what.
    is_agent = ctx.actor == "agent"
    case = None
    if is_agent:
        if case_id is not None:
            return refuse("Only a supervisor can issue a refund under a case.", detail="agent sent a case_id")
        br1 = rules.needs_supervisor(value)
        if not br1.allowed:
            return refuse(br1.reason + " I can pass this to our team with escalate_to_human.",
                          "escalate_to_human", "BR-1: agent over the limit")
    else:
        if case_id is None and value > rules.SUPERVISOR_THRESHOLD:
            return refuse(f"A supervisor refund over ${rules.SUPERVISOR_THRESHOLD} needs the case_id it approves.",
                          detail="BR-1: supervisor without a case")
        if case_id is not None:
            case = repo.get_case(str(case_id))
            if (case is None or case.customer_id != ctx.customer_id
                    or (case.order_id is not None and case.order_id != oid)):
                return refuse(f"There is no case {case_id} for this customer and order.")
            if case.status is not CaseStatus.OPEN:
                return refuse(f"Case {case.case_id} was already {case.status.value}.")
            if case.amount is not None and value > case.amount:
                return refuse(f"Case {case.case_id} was opened for ${case.amount:,.2f}, not ${value:,.2f}.")

    # 4. BR-7 for the agent (the repo checks it again at write time).
    if is_agent:
        cap = rules.daily_cap_decision(value, repo.refunds_today_total(now.astimezone(UTC).date()))
        if not cap.allowed:
            return refuse(cap.reason, "escalate_to_human", "BR-7: daily cap")

    refund = Refund(
        refund_id=refund_id_for(claims.token_id), order_id=oid, customer_id=ctx.customer_id,
        line_no=line_no, qty=claims.qty, amount=value, reason=claims.reason, status=RefundStatus.ISSUED,
        actor=ctx.actor, created_at=now.astimezone(UTC).date(), idempotency_key=claims.token_id,
        case_id=case.case_id if case else None,
    )
    # 5. The write, with BR-5 (and BR-7) checked again under the repo's lock.
    try:
        repo.add_refund(refund, agent_daily_cap=rules.DAILY_AGENT_CAP if is_agent else None)
    except ConflictError as e:
        if e.existing is not None and e.existing.idempotency_key == claims.token_id:
            audit(repo, ctx, now, NAME, target, "duplicate", f"same token as {e.existing.refund_id}")
            return _done(e.existing, duplicate=True)
        return refuse("This refund conflicts with one that already exists. Please check eligibility again.",
                      "check_refund_eligibility", str(e))
    except OverRefundError as e:
        return refuse("That is more than is left to refund on this item. Please check eligibility again.",
                      "check_refund_eligibility", f"BR-5 at write time: {e}")
    except DailyCapError as e:
        return refuse("Our virtual assistant has reached today's limit for instant refunds, "
                      "so a member of our team will issue this one.", "escalate_to_human",
                      f"BR-7 at write time: {e}")

    if case is not None:
        repo.decide_case(case.case_id, status=CaseStatus.APPROVED, by=ctx.actor, at=now,
                         reason="approved by supervisor", refund_id=refund.refund_id)
    audit(repo, ctx, now, NAME, target, "allow",
          f"{refund.refund_id}: {refund.qty} unit(s), ${refund.amount}" + (f", case {case.case_id}" if case else ""))
    return _done(refund, duplicate=False)
