"""The repository: the one door between the business layer and storage (Phase 1, Step 4).

Tools (Steps 5-8) talk only to the `Repo` protocol below. Storage can then change
underneath them without touching tool code:

    InMemoryRepo  (this step: built from mock-data/ via the Step 2 loader)
    DynamoRepo    (Step 9: DynamoDB Local / AWS Emulator, then real DynamoDB in Phase 2)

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

Two design choices worth noticing:
- get_order needs the customer_id. The Orders table is keyed that way, so asking for
  "someone else's order" isn't a check that could be forgotten: there's no call for it.
  This is BR-6 at the storage level. Step 5 adds it at the tool level.
- add_refund refuses a second live refund with the same idempotency key, and the check
  and the write happen under one lock. That is the in-memory version of a DynamoDB
  conditional write: two requests racing for the same refund can't both win.
"""

from __future__ import annotations

import threading
from datetime import date
from decimal import Decimal
from typing import Protocol, runtime_checkable

from agent.core.data_loader import MockData, load_all
from agent.core.models import Case, Order, Product, Refund, RefundStatus
from agent.core.policy.rules import agent_refunds_total

# Refunds that block another one with the same idempotency key. A denied refund
# doesn't: the customer may ask again.
_LIVE = frozenset({RefundStatus.ISSUED, RefundStatus.PENDING_APPROVAL})


class RepoError(Exception):
    """A write was refused by storage."""


class ConflictError(RepoError):
    """The write would duplicate something that already exists (HTTP 409 in Step 18)."""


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

    def add_refund(self, refund: Refund) -> Refund:
        """Store a refund. Raises ConflictError on a duplicate refund_id or a second live
        refund with the same idempotency key, and RepoError if the order doesn't match."""
        ...

    def add_case(self, case: Case) -> Case:
        """Store a new case. Raises ConflictError if the case_id exists."""
        ...

    def refunds_today_total(self, day: date) -> Decimal:
        """Total the agent issued on `day` (UTC). Used by BR-7."""
        ...


class InMemoryRepo:
    """A Repo backed by Python dicts. Writes last only as long as the process."""

    def __init__(self, data: MockData) -> None:
        # Copy, so writes here never change the loader's data (or another repo's).
        self._customers = dict(data.customers)
        self._orders = dict(data.orders)
        self._products = dict(data.products)
        self._refunds: list[Refund] = list(data.refunds)
        self._cases: dict[str, Case] = {}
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

    # ---- writes ---------------------------------------------------------------------

    def add_refund(self, refund: Refund) -> Refund:
        order = self._orders.get(refund.order_id)
        if order is None or order.customer_id != refund.customer_id:
            raise RepoError(f"refund {refund.refund_id}: no order {refund.order_id} for {refund.customer_id}")
        if order.line(refund.line_no) is None:
            raise RepoError(f"refund {refund.refund_id}: order {refund.order_id} has no line {refund.line_no}")
        with self._lock:  # check and write together, like a conditional PutItem
            for r in self._refunds:
                if r.refund_id == refund.refund_id:
                    raise ConflictError(f"refund {refund.refund_id} already exists")
                if (refund.status in _LIVE and r.status in _LIVE
                        and r.idempotency_key == refund.idempotency_key):
                    raise ConflictError(
                        f"{refund.idempotency_key} already has refund {r.refund_id} ({r.status})"
                    )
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
