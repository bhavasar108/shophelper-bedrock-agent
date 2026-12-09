"""escalate_to_human: open a case for a supervisor (Phase 1, Step 7; SPEC 4.4 and 5).

Model-visible arguments: `reason`, `summary`, optional `order_id` and `amount`.

    escalate_to_human(ctx, repo, clock, reason="refund_over_limit",
                      summary="Sofa arrived with a torn seam.", order_id="O-10047", amount="649.00")

- The case belongs to ctx.customer_id, never to a customer the model names (BR-6).
- `amount` is informational for refund_over_limit etc., and is the requested amount for
  `goodwill` (anything that isn't whole units, "Option B"). A supervisor refund under the
  case may not go above it (issue_refund checks).
- The summary is model-written text. It is capped at 1,000 characters and PII-masked,
  because it ends up in the supervisor queue and the logs.
- Asking again for the same order and reason returns the open case instead of a new one,
  so a retrying model can't flood the queue.
Low risk (no money moves), but still audited.
"""

from __future__ import annotations

import secrets
from typing import Any

from agent.core.guardrails.pii import mask_pii
from agent.core.models import Case, CaseReason, CaseStatus
from agent.core.ports import ToolContext
from agent.core.repo import ConflictError, Repo
from agent.core.tokens import Clock
from agent.core.tools.audit import audit
from agent.core.tools.issue_refund import parse_amount
from agent.core.tools.lookup_order import normalize_order_id, not_found

NAME = "escalate_to_human"
SLA = "1 business day"
SUMMARY_LIMIT = 1000
_REASONS = ", ".join(r.value for r in CaseReason)


def _new_case_id() -> str:
    return "CASE-" + secrets.token_hex(3).upper()


def _answer(case: Case, already_open: bool) -> dict[str, Any]:
    opened = "is already open" if already_open else "is open"
    return {"escalated": True, "already_open": already_open, "case_id": case.case_id,
            "status": case.status.value, "sla": SLA,
            "message": f"Case {case.case_id} {opened}. A member of our team will get back to you "
                       f"within {SLA}."}


def escalate_to_human(ctx: ToolContext, repo: Repo, clock: Clock, reason: str, summary: str,
                      order_id: str | None = None, amount: Any = None) -> dict[str, Any]:
    now = clock()
    try:
        case_reason = CaseReason(str(reason).strip().lower())
    except ValueError:
        return {"escalated": False, "reason": f"The reason must be one of: {_REASONS}."}
    text = " ".join(str(summary or "").split())
    if not text:
        return {"escalated": False, "reason": "Please add a short summary for our team."}
    if len(text) > SUMMARY_LIMIT:
        text = text[: SUMMARY_LIMIT - 1] + "…"
    text = mask_pii(text)

    oid = None
    if order_id is not None and str(order_id).strip():
        oid = normalize_order_id(str(order_id))
        if oid is None:
            return {"escalated": False, "reason": "Order numbers look like O-12345. Please check the number."}
        if repo.get_order(ctx.customer_id, oid) is None:
            return {"escalated": False, "reason": not_found(oid)["message"]}
    value = None
    if amount is not None and str(amount).strip():
        value = parse_amount(amount)
        if value is None:
            return {"escalated": False, "reason": "The amount must be a positive number of dollars and cents."}
    if case_reason is CaseReason.GOODWILL and (oid is None or value is None):
        return {"escalated": False, "reason": "A goodwill request needs the order and the amount asked for."}

    for open_case in repo.list_cases(ctx.customer_id):
        if (open_case.status is CaseStatus.OPEN and open_case.order_id == oid
                and open_case.reason is case_reason):
            audit(repo, ctx, now, NAME, open_case.case_id, "duplicate", "same order and reason already open")
            return _answer(open_case, already_open=True)

    for _ in range(5):  # a 6-hex-digit id can collide; try another
        case = Case(case_id=_new_case_id(), customer_id=ctx.customer_id, order_id=oid, reason=case_reason,
                    amount=value, summary=text, created_at=now)
        try:
            repo.add_case(case)
            break
        except ConflictError:
            continue
    else:  # pragma: no cover - five collisions in a row
        raise RuntimeError("could not allocate a case id")
    audit(repo, ctx, now, NAME, case.case_id, "allow", f"{case_reason.value}" + (f" {oid}" if oid else ""))
    return _answer(case, already_open=False)
