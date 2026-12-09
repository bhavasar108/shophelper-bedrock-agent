"""Step 2: the models accept good data and reject bad data loudly."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from agent.core.models import Order, OrderLine, Product, Refund


def make_order(**overrides) -> dict:
    """A valid order as raw data; tests change one thing at a time."""
    order = {
        "order_id": "O-99001",
        "customer_id": "C-1001",
        "status": "delivered",
        "placed_at": "2026-11-01T10:00:00Z",
        "delivered_at": "2026-11-05T10:00:00Z",
        "lines": [
            {"line_no": 1, "sku": "SKU-LMP-001", "name": "Lamp", "qty": 2, "unit_price": "64.00", "final_sale": False},
            {"line_no": 2, "sku": "SKU-VAS-001", "name": "Vase", "qty": 1, "unit_price": "32.00", "final_sale": True},
        ],
        "subtotal": "160.00",
        "shipping": "5.00",
        "total": "165.00",
        "payment_last4": "4242",
        "payment_method": "visa",
    }
    order.update(overrides)
    return order


def test_valid_order_parses_and_money_is_decimal():
    o = Order.model_validate(make_order())
    assert isinstance(o.total, Decimal)
    assert o.lines[0].line_total == Decimal("128.00")
    assert o.line(2).final_sale is True
    assert o.line(9) is None


def test_float_trap_is_avoided():
    # With floats, 0.1 + 0.2 == 0.30000000000000004. Decimal keeps refunds exact.
    assert 0.1 + 0.2 != 0.3
    assert Decimal("0.1") + Decimal("0.2") == Decimal("0.3")


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"subtotal": "159.99", "total": "164.99"}, "subtotal"),
        ({"total": "999.00"}, "total does not equal"),
        ({"delivered_at": None}, "needs delivered_at"),
        ({"delivered_at": "2026-10-01T00:00:00Z"}, "delivered before"),
        ({"order_id": "12345"}, "order_id"),
        ({"status": "teleported"}, "status"),
        ({"payment_last4": "4242424242424242"}, "payment_last4"),
        ({"surprise_field": 1}, "surprise_field"),
        ({"lines": []}, "lines"),
    ],
)
def test_bad_orders_are_rejected(overrides, message):
    with pytest.raises(ValidationError) as e:
        Order.model_validate(make_order(**overrides))
    assert message in str(e.value)


def test_duplicate_line_numbers_rejected():
    lines = make_order()["lines"]
    lines[1] = {**lines[1], "line_no": 1}
    with pytest.raises(ValidationError, match="duplicate line_no"):
        Order.model_validate(make_order(lines=lines))


def test_models_are_immutable():
    o = Order.model_validate(make_order())
    with pytest.raises(ValidationError):
        o.total = Decimal("0")


def test_timestamps_must_have_a_timezone():
    with pytest.raises(ValidationError):
        Order.model_validate(make_order(placed_at=datetime(2026, 11, 1)))  # naive
    o = Order.model_validate(make_order(placed_at=datetime(2026, 11, 1, tzinfo=timezone.utc)))
    assert o.placed_at.tzinfo is not None


def test_money_has_at_most_two_decimals_and_is_positive():
    with pytest.raises(ValidationError):
        Product(sku="SKU-LMP-001", name="Lamp", category="lighting", price=Decimal("64.001"), final_sale=False, warranty_months=12)
    with pytest.raises(ValidationError):
        OrderLine(line_no=1, sku="SKU-LMP-001", name="Lamp", qty=1, unit_price=Decimal("-1"), final_sale=False)


@pytest.mark.parametrize("actor, ok", [("agent", True), ("supervisor:S-01", True), ("supervisor", False), ("customer", False), ("admin", False)])
def test_refund_actor_must_be_agent_or_named_supervisor(actor, ok):
    raw = {
        "refund_id": "RF-0099", "order_id": "O-99001", "customer_id": "C-1001", "line_no": 1,
        "amount": "10.00", "reason": "damaged", "status": "issued", "actor": actor,
        "created_at": "2026-11-20", "idempotency_key": "O-99001#1",
    }
    if ok:
        assert Refund.model_validate(raw).actor == actor
    else:
        with pytest.raises(ValidationError):
            Refund.model_validate(raw)


@pytest.mark.parametrize("key, ok", [
    ("suX-cxDcq1dg5awh", True),    # a token_id (Step 7)
    ("seed-RF-0001", True),        # the generated history
    ("O-99001#2", True),           # the old per-line form is still a valid string
    ("abc", False),                # too short
    ("has space here", False),
    ("x" * 65, False),             # too long
])
def test_refund_idempotency_key_format(key, ok):
    # Step 7: the key is the confirmation token's token_id, no longer tied to order_id#line_no,
    # so one line can have several refunds (whole units, "Option B").
    raw = {
        "refund_id": "RF-0099", "order_id": "O-99001", "customer_id": "C-1001", "line_no": 1,
        "amount": "10.00", "reason": "damaged", "status": "issued", "actor": "agent",
        "created_at": "2026-11-20", "idempotency_key": key,
    }
    if ok:
        assert Refund.model_validate(raw).idempotency_key == key
    else:
        with pytest.raises(ValidationError, match="idempotency_key"):
            Refund.model_validate(raw)


@pytest.mark.parametrize("qty, ok", [(None, True), (1, True), (3, True), (0, False), (-1, False)])
def test_refund_qty_is_whole_units_or_none(qty, ok):
    raw = {
        "refund_id": "RF-0099", "order_id": "O-99001", "customer_id": "C-1001", "line_no": 1, "qty": qty,
        "amount": "10.00", "reason": "damaged", "status": "issued", "actor": "agent",
        "created_at": "2026-11-20", "idempotency_key": "seed-RF-0099",
    }
    if ok:
        assert Refund.model_validate(raw).qty == qty
    else:
        with pytest.raises(ValidationError):
            Refund.model_validate(raw)
