"""Domain models for ShopHelper (Phase 1, Step 2).

These are the shapes that flow through the whole system: they are loaded from
mock-data/ now, stored as DynamoDB items in Step 9, and returned (masked) by tools.
Field names follow docs/SPEC.md section 8.

Design choices worth noticing:
- Money is Decimal, never float: 0.1 + 0.2 != 0.3 in floats, and refunds must add up exactly.
- Models are frozen (immutable) and reject unknown fields, so a typo in data or code fails loudly.
- Cross-field rules (totals add up, a delivered order has a delivery date) are checked here,
  so bad data can't reach the business rules in Step 3.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# ---- shared types -----------------------------------------------------------------

Money = Annotated[Decimal, Field(ge=0, max_digits=10, decimal_places=2)]
PositiveMoney = Annotated[Decimal, Field(gt=0, max_digits=10, decimal_places=2)]

CustomerId = Annotated[str, Field(pattern=r"^C-\d{4}$")]
OrderId = Annotated[str, Field(pattern=r"^O-\d{5}$")]
Sku = Annotated[str, Field(pattern=r"^SKU-[A-Z]{3}-\d{3}$")]
RefundId = Annotated[str, Field(pattern=r"^RF-[0-9A-Z]{4,}$")]
CaseId = Annotated[str, Field(pattern=r"^CASE-[0-9A-Z]{4,}$")]
# "agent" or "supervisor:<staff id>", so the audit trail shows who moved money
Actor = Annotated[str, Field(pattern=r"^(agent|supervisor:S-\d{2,})$")]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class OrderStatus(StrEnum):
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    RETURNED = "returned"
    LOST = "lost"
    CANCELLED = "cancelled"


class RefundReason(StrEnum):
    DAMAGED = "damaged"
    WRONG_ITEM = "wrong_item"
    NOT_AS_DESCRIBED = "not_as_described"
    CHANGED_MIND = "changed_mind"
    NOT_RECEIVED = "not_received"


class RefundStatus(StrEnum):
    ISSUED = "issued"
    PENDING_APPROVAL = "pending_approval"
    DENIED = "denied"


class CaseStatus(StrEnum):
    OPEN = "open"
    APPROVED = "approved"
    DENIED = "denied"


# ---- customers --------------------------------------------------------------------

class Address(_Model):
    street: str  # PII: never shown to the agent (SPEC section 8)
    city: str
    state: str = Field(min_length=2, max_length=2)
    postal_code: str
    country: str = Field(min_length=2, max_length=2)


class Customer(_Model):
    customer_id: CustomerId
    first_name: str
    last_name: str
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str
    tier: Literal["standard", "plus"]
    created_at: date
    address: Address
    risk_flags: list[str] = []
    fictional: bool = True

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"


# ---- products ---------------------------------------------------------------------

class Product(_Model):
    sku: Sku
    name: str
    category: str
    price: PositiveMoney
    final_sale: bool
    warranty_months: int = Field(ge=0)


# ---- orders -----------------------------------------------------------------------

class OrderLine(_Model):
    line_no: int = Field(ge=1)
    sku: Sku
    name: str
    qty: int = Field(ge=1)
    unit_price: PositiveMoney
    final_sale: bool

    @property
    def line_total(self) -> Decimal:
        """What the customer paid for this line: the most that can ever be refunded on it."""
        return self.unit_price * self.qty


class Order(_Model):
    order_id: OrderId
    customer_id: CustomerId
    status: OrderStatus
    placed_at: AwareDatetime
    shipped_at: AwareDatetime | None = None
    delivered_at: AwareDatetime | None = None
    estimated_delivery: date | None = None
    carrier: str | None = None
    tracking_number: str | None = None
    lines: list[OrderLine] = Field(min_length=1)
    subtotal: Money
    shipping: Money
    total: Money
    payment_last4: str = Field(pattern=r"^\d{4}$")
    payment_method: Literal["visa", "mastercard", "amex", "paypal"]
    notes: str = ""  # free text: may contain prompt injection (SPEC section 10.4), treat as data
    fictional: bool = True

    @model_validator(mode="after")
    def _check_consistency(self) -> Order:
        line_nos = [line.line_no for line in self.lines]
        if len(line_nos) != len(set(line_nos)):
            raise ValueError(f"{self.order_id}: duplicate line_no in {line_nos}")
        if sum((line.line_total for line in self.lines), Decimal(0)) != self.subtotal:
            raise ValueError(f"{self.order_id}: subtotal does not equal the sum of its lines")
        if self.subtotal + self.shipping != self.total:
            raise ValueError(f"{self.order_id}: total does not equal subtotal + shipping")
        if self.status in (OrderStatus.DELIVERED, OrderStatus.RETURNED) and self.delivered_at is None:
            raise ValueError(f"{self.order_id}: status {self.status} needs delivered_at")
        if self.delivered_at and self.delivered_at < self.placed_at:
            raise ValueError(f"{self.order_id}: delivered before it was placed")
        return self

    def line(self, line_no: int) -> OrderLine | None:
        return next((line for line in self.lines if line.line_no == line_no), None)


# ---- refunds and cases ------------------------------------------------------------

class Refund(_Model):
    """One refund record. Step 7: refunds are counted in whole units ("Option B").

    - `qty` is how many units were refunded. None means "not a whole number of units", which
      only a human can issue (a goodwill amount through a case).
    - `idempotency_key` is the confirmation token's token_id for refunds issue_refund writes
      (one token pays out once), and "seed-<refund_id>" for the generated history.
    """

    refund_id: RefundId
    order_id: OrderId
    customer_id: CustomerId
    line_no: int = Field(ge=1)
    qty: int | None = Field(default=None, ge=1)
    amount: PositiveMoney
    reason: RefundReason
    status: RefundStatus
    actor: Actor
    created_at: date
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_#-]{6,64}$")
    case_id: CaseId | None = None  # the escalation a supervisor approved it under
    fictional: bool = True


class CaseReason(StrEnum):
    """Why a conversation went to a human (docs/SPEC.md section 4.4, plus goodwill and the daily cap)."""

    REFUND_OVER_LIMIT = "refund_over_limit"      # BR-1
    FREQUENT_REFUNDER = "frequent_refunder"      # BR-4
    DAILY_CAP = "daily_cap"                      # BR-7
    LOST_PARCEL = "lost_parcel"                  # carrier claim
    GOODWILL = "goodwill"                        # an amount that isn't whole units ("Option B")
    CUSTOMER_REQUEST = "customer_request"        # the customer asked for a person
    GROUNDING_FAILURE = "grounding_failure"
    SECURITY_REVIEW = "security_review"
    OTHER = "other"


class Case(_Model):
    """A supervisor escalation, created by escalate_to_human (Step 7)."""

    case_id: CaseId
    customer_id: CustomerId
    order_id: OrderId | None = None
    reason: CaseReason
    amount: Money | None = None
    summary: str = Field(max_length=1000)
    status: CaseStatus = CaseStatus.OPEN
    assigned_to: str | None = None
    flags: list[str] = []
    created_at: AwareDatetime
    decided_at: AwareDatetime | None = None
    decided_by: Actor | None = None
    decision_reason: str | None = None
    refund_id: RefundId | None = None  # set when an approval issued a refund


class AuditEvent(_Model):
    """One line of the audit log (SPEC section 8, AuditLog table). Allowed AND refused actions are logged:
    a refused issue_refund means something upstream tried, and that is worth a look."""

    event_id: str
    ts: AwareDatetime
    session_id: str
    actor: Actor
    customer_id: CustomerId
    action: str                       # the tool name
    target: str                       # what it acted on, e.g. "O-10034#1" or "CASE-1A2B3C"
    decision: Literal["allow", "deny", "duplicate"]
    detail: str = ""                  # plain-language reason, never secrets or tokens


# ---- business-rule decisions (Step 3) -----------------------------------------------

class RuleId(StrEnum):
    """Business rules from docs/SPEC.md section 4.5."""

    BR1_SUPERVISOR_APPROVAL = "BR-1"
    BR2_REFUND_WINDOW = "BR-2"
    BR3_FINAL_SALE = "BR-3"
    BR4_FREQUENT_REFUNDER = "BR-4"
    BR5_REFUNDABLE_AMOUNT = "BR-5"
    BR6_OWN_ORDERS_ONLY = "BR-6"
    BR7_DAILY_CAP = "BR-7"


class Outcome(StrEnum):
    """What a rule says about an agent refund. The same three outcomes Cedar and Greenlight use."""

    ALLOW = "allow"        # this rule does not stand in the way
    DENY = "deny"          # not refundable: nobody should issue it
    ESCALATE = "escalate"  # the agent may not issue it, but a human may (BR-1, BR-4, BR-7)


class RuleDecision(_Model):
    rule: RuleId
    outcome: Outcome
    reason: str  # plain language, safe to read out to the customer
    amount: Money | None = None  # set by rules that compute money (BR-5)

    @property
    def allowed(self) -> bool:
        return self.outcome is Outcome.ALLOW
