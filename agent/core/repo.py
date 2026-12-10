"""The repository: the one door between the business layer and storage (Phase 1, Step 4).

Tools (Steps 5-8) talk only to the `Repo` protocol below. Storage can then change
underneath them without touching tool code:

    InMemoryRepo  (Step 4: built from mock-data/ via the Step 2 loader)
    DynamoRepo    (Step 9, agent/core/repo_dynamodb.py: moto, DynamoDB Local, AWS Emulator,
                   then real DynamoDB in Phase 2)

open_repo() at the bottom picks one from the REPO env var (memory | dynamodb).

Each method maps to one DynamoDB access pattern from docs/SPEC.md section 8, so the
in-memory version can't quietly do something DynamoDB couldn't:

    get_order(customer_id, order_id)   Orders  GetItem (PK customer_id, SK order_id)
    list_orders(customer_id)           Orders  Query on PK customer_id
    get_product(sku)                   Products GetItem
    list_refunds(order_id)             Refunds Query on PK order_id
    list_customer_refunds(customer_id) Refunds Query on customer-date-index
    add_refund(refund)                 Refunds PutItem with a condition (no double refund)
    add_case(case)                     Cases   PutItem with a condition (new case_id)
    refunds_today_total(day)           a sum over the day's refunds (a counter item in DynamoDB)

    add_refund(refund, cap)            Refunds conditional write (no double refund, BR-5, BR-7)
    get_case / list_cases / add_case   Cases   GetItem / Query / conditional PutItem
    decide_case(...)                   Cases   UpdateItem with a condition (status = open)
    add_audit / list_audit             AuditLog PutItem / Query

Design choices worth noticing:
- get_order needs the customer_id. The Orders table is keyed that way, so asking for
  "someone else's order" isn't a check that could be forgotten: there's no call for it.
  This is BR-6 at the storage level. Step 5 adds it at the tool level.
- add_refund is the last line of defence (Step 7). Under one lock, the way a DynamoDB
  conditional write (or TransactWriteItems) would, it refuses:
    * a second live refund with the same idempotency key (the token_id): ConflictError,
      which carries the refund that already exists, so a retry can return the same refund_id;
    * more money on the line than was paid, minus earlier refunds (BR-5): OverRefundError;
    * an agent refund that takes today's agent total over the cap (BR-7): DailyCapError.
  The tools check all of this first. The repo checks it again at the moment of writing, so
  two requests racing each other can't both get through.
"""

from __future__ import annotations

import os
import threading
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from agent.core.data_loader import MockData, load_all
from agent.core.models import AuditEvent, Case, CaseStatus, Order, Product, Refund, RefundStatus
from agent.core.policy.rules import agent_refunds_total

# Refunds that use up money and block another one with the same idempotency key.
# A denied refund doesn't: the customer may ask again.
_LIVE = frozenset({RefundStatus.ISSUED, RefundStatus.PENDING_APPROVAL})


class RepoError(Exception):
    """A write was refused by storage."""


class ConflictError(RepoError):
    """The write would duplicate something that already exists (HTTP 409 in Step 18)."""

    def __init__(self, message: str, existing: Refund | None = None) -> None:
        super().__init__(message)
        self.existing = existing


class OverRefundError(RepoError):
    """BR-5 at write time: the refund is more than is left on the line."""


class DailyCapError(RepoError):
    """BR-7 at write time: the refund would take the agent over today's cap."""


@runtime_checkable
class Repo(Protocol):
    def get_order(self, customer_id: str, order_id: str) -> Order | None:
        """The order, only if it belongs to this customer. None otherwise."""
        ...

    def list_orders(self, customer_id: str) -> list[Order]:
        """This customer's orders, newest first."""
        ...

    def get_product(self, sku: str) -> Product | None: ...

    def list_refunds(self, order_id: str) -> list[Refund]:
        """Every refund record on this order (any status), oldest first."""
        ...

    def list_customer_refunds(self, customer_id: str) -> list[Refund]:
        """Every refund record for this customer (any status), oldest first. Used by BR-4."""
        ...

    def add_refund(self, refund: Refund, agent_daily_cap: Decimal | None = None) -> Refund:
        """Store a refund. Raises ConflictError (duplicate refund_id or idempotency key),
        OverRefundError (BR-5), DailyCapError (BR-7, agent refunds only, when a cap is given)
        and RepoError if the order doesn't match."""
        ...

    def refunds_today_total(self, day: date) -> Decimal:
        """Total the agent issued on `day` (UTC). Used by BR-7."""
        ...

    def get_case(self, case_id: str) -> Case | None: ...

    def list_cases(self, customer_id: str) -> list[Case]:
        """This customer's cases, oldest first."""
        ...

    def add_case(self, case: Case) -> Case:
        """Store a new case. Raises ConflictError if the case_id exists."""
        ...

    def decide_case(self, case_id: str, *, status: CaseStatus, by: str, at: datetime,
                    reason: str | None = None, refund_id: str | None = None) -> Case:
        """Approve or deny an open case. Raises ConflictError if it is no longer open."""
        ...

    def add_audit(self, event: AuditEvent) -> AuditEvent: ...

    def list_audit(self) -> list[AuditEvent]: ...


class InMemoryRepo:
    """A Repo backed by Python dicts. Writes last only as long as the process
    (the CLI saves them between commands with export_writes / import_writes)."""

    def __init__(self, data: MockData) -> None:
        # Copy, so writes here never change the loader's data (or another repo's).
        self._customers = dict(data.customers)
        self._orders = dict(data.orders)
        self._products = dict(data.products)
        self._refunds: list[Refund] = list(data.refunds)
        self._seeded = len(self._refunds)
        self._cases: dict[str, Case] = {}
        self._audit: list[AuditEvent] = []
        self._lock = threading.Lock()

    @classmethod
    def from_mock_data(cls, directory=None) -> InMemoryRepo:
        """Load and validate mock-data/ (or `directory`) and build a repo from it."""
        return cls(load_all(directory))

    # ---- reads ----------------------------------------------------------------------

    def get_order(self, customer_id: str, order_id: str) -> Order | None:
        order = self._orders.get(order_id)
        return order if order is not None and order.customer_id == customer_id else None

    def list_orders(self, customer_id: str) -> list[Order]:
        return sorted(
            (o for o in self._orders.values() if o.customer_id == customer_id),
            key=lambda o: o.placed_at,
            reverse=True,
        )

    def get_product(self, sku: str) -> Product | None:
        return self._products.get(sku)

    def list_refunds(self, order_id: str) -> list[Refund]:
        with self._lock:
            return [r for r in self._refunds if r.order_id == order_id]

    def list_customer_refunds(self, customer_id: str) -> list[Refund]:
        with self._lock:
            return [r for r in self._refunds if r.customer_id == customer_id]

    def refunds_today_total(self, day: date) -> Decimal:
        with self._lock:
            return agent_refunds_total(self._refunds, day)

    def get_case(self, case_id: str) -> Case | None:
        return self._cases.get(case_id)

    def list_cases(self, customer_id: str) -> list[Case]:
        with self._lock:
            return [c for c in self._cases.values() if c.customer_id == customer_id]

    def list_audit(self) -> list[AuditEvent]:
        with self._lock:
            return list(self._audit)

    # ---- writes ---------------------------------------------------------------------

    def add_refund(self, refund: Refund, agent_daily_cap: Decimal | None = None) -> Refund:
        order = self._orders.get(refund.order_id)
        if order is None or order.customer_id != refund.customer_id:
            raise RepoError(f"refund {refund.refund_id}: no order {refund.order_id} for {refund.customer_id}")
        line = order.line(refund.line_no)
        if line is None:
            raise RepoError(f"refund {refund.refund_id}: order {refund.order_id} has no line {refund.line_no}")
        with self._lock:  # check and write together, like a conditional write
            for r in self._refunds:
                if r.refund_id == refund.refund_id:
                    raise ConflictError(f"refund {refund.refund_id} already exists", existing=r)
                if (refund.status in _LIVE and r.status in _LIVE
                        and r.idempotency_key == refund.idempotency_key):
                    raise ConflictError(
                        f"{refund.idempotency_key} already has refund {r.refund_id} ({r.status})", existing=r)
            if refund.status in _LIVE:
                used = sum((r.amount for r in self._refunds if r.order_id == refund.order_id
                            and r.line_no == refund.line_no and r.status in _LIVE), Decimal("0.00"))
                if used + refund.amount > line.line_total:
                    raise OverRefundError(
                        f"{refund.order_id} line {refund.line_no}: {used} already refunded of "
                        f"{line.line_total}, so {refund.amount} more is too much")
            if (agent_daily_cap is not None and refund.actor == "agent"
                    and refund.status is RefundStatus.ISSUED):
                today = agent_refunds_total(self._refunds, refund.created_at)
                if today + refund.amount > agent_daily_cap:
                    raise DailyCapError(f"agent refunds on {refund.created_at}: {today} + {refund.amount} "
                                        f"is over the {agent_daily_cap} cap")
            self._refunds.append(refund)
        return refund

    def add_case(self, case: Case) -> Case:
        if case.customer_id not in self._customers:
            raise RepoError(f"case {case.case_id}: unknown customer {case.customer_id}")
        if case.order_id is not None and self.get_order(case.customer_id, case.order_id) is None:
            raise RepoError(f"case {case.case_id}: no order {case.order_id} for {case.customer_id}")
        with self._lock:
            if case.case_id in self._cases:
                raise ConflictError(f"case {case.case_id} already exists")
            self._cases[case.case_id] = case
        return case

    def decide_case(self, case_id: str, *, status: CaseStatus, by: str, at: datetime,
                    reason: str | None = None, refund_id: str | None = None) -> Case:
        if status is CaseStatus.OPEN:
            raise ValueError("a decision is approved or denied, not open")
        with self._lock:  # UpdateItem ... ConditionExpression status = open
            case = self._cases.get(case_id)
            if case is None:
                raise RepoError(f"no case {case_id}")
            if case.status is not CaseStatus.OPEN:
                raise ConflictError(f"case {case_id} was already {case.status}")
            decided = case.model_copy(update={"status": status, "decided_by": by, "decided_at": at,
                                              "decision_reason": reason, "refund_id": refund_id})
            self._cases[case_id] = Case.model_validate(decided.model_dump())  # re-validate the update
        return self._cases[case_id]

    def add_audit(self, event: AuditEvent) -> AuditEvent:
        with self._lock:
            self._audit.append(event)
        return event

    # ---- saving writes between CLI commands -------------------------------------------

    def export_writes(self) -> dict[str, Any]:
        """Everything written since the mock data was loaded, as JSON-ready data."""
        with self._lock:
            return {
                "refunds": [r.model_dump(mode="json") for r in self._refunds[self._seeded:]],
                "cases": [c.model_dump(mode="json") for c in self._cases.values()],
                "audit": [e.model_dump(mode="json") for e in self._audit],
            }

    def import_writes(self, writes: dict[str, Any]) -> None:
        """Replay export_writes() output on a fresh repo. Refunds go through add_refund again."""
        for c in writes.get("cases", []):
            case = Case.model_validate(c)
            with self._lock:
                self._cases[case.case_id] = case
        for r in writes.get("refunds", []):
            self.add_refund(Refund.model_validate(r))
        for e in writes.get("audit", []):
            self.add_audit(AuditEvent.model_validate(e))


# ---- choosing a repo (Step 9) -------------------------------------------------------------

REPO_KINDS = ("memory", "dynamodb")


def open_repo(kind: str | None = None) -> Repo:
    """The repo named by `kind`, or by the REPO env var: memory (default) or dynamodb.

    Nothing else in the code names a repo class, so swapping storage is a setting, not an edit.
    """
    kind = (kind or os.environ.get("REPO") or "memory").strip().lower()
    if kind == "memory":
        return InMemoryRepo.from_mock_data()
    if kind == "dynamodb":
        from agent.core.repo_dynamodb import DynamoRepo  # only memory mode works without boto3 set up

        return DynamoRepo.from_env()
    raise ValueError(f"REPO={kind!r}: use one of {', '.join(REPO_KINDS)}")
