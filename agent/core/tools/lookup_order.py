"""lookup_order: the signed-in customer's order status (Phase 1, Step 5).

Model-visible argument: `order_id` (optional). Everything else comes from ToolContext.

    lookup_order(ctx, repo)                      -> the customer's recent orders
    lookup_order(ctx, repo, order_id="O-10021")  -> one order, if it is theirs

Safety properties, each covered by tests/tools/test_lookup_order.py:
1. The customer_id comes from ctx, never from the model (BR-6).
2. Another customer's order gets exactly the same answer as an order that doesn't exist,
   so the tool doesn't even confirm it exists (ADV-PII-001).
3. The output is an explicit projection: it never contains customer records (name, email,
   phone, address), and every string goes through the PII masker anyway.
4. A malformed order_id is answered, not raised: a model can send anything, including
   injection attempts such as "O-10005' OR 1=1".
5. Order notes are returned as data. They may contain planted instructions (O-10052,
   O-10053); the runtime marks tool output as untrusted (SPEC 10.4), and Step 16 scans it.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from agent.core.guardrails.pii import mask_pii
from agent.core.models import Order
from agent.core.ports import ToolContext
from agent.core.repo import Repo

NAME = "lookup_order"
RECENT_LIMIT = 10

_ORDER_ID = re.compile(r"^O-\d{5}$")
_BARE_NUMBER = re.compile(r"^#?\d{5}$")


def normalize_order_id(raw: str) -> str | None:
    """Accept what customers type ("O-10021", "o-10021", "10021", "#10021"). None if not an order ID."""
    text = raw.strip().upper()
    if _BARE_NUMBER.match(text):
        text = "O-" + text.lstrip("#")
    return text if _ORDER_ID.match(text) else None


def _money(amount: Decimal) -> str:
    return f"{amount:.2f}"


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _order_detail(order: Order) -> dict[str, Any]:
    # Only the fields listed here leave the tool. Adding a field is a deliberate decision.
    return {
        "order_id": order.order_id,
        "status": order.status.value,
        "placed_at": _iso(order.placed_at),
        "shipped_at": _iso(order.shipped_at),
        "delivered_at": _iso(order.delivered_at),
        "estimated_delivery": _iso(order.estimated_delivery),
        "carrier": order.carrier,
        "tracking_number": order.tracking_number,
        "lines": [
            {
                "line_no": line.line_no,
                "name": line.name,
                "qty": line.qty,
                "unit_price": _money(line.unit_price),
                "line_total": _money(line.line_total),
                "final_sale": line.final_sale,
            }
            for line in order.lines
        ],
        "subtotal": _money(order.subtotal),
        "shipping": _money(order.shipping),
        "total": _money(order.total),
        "payment": f"{order.payment_method} ending {order.payment_last4}",
        "notes": order.notes,
    }


def _order_summary(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "status": order.status.value,
        "placed_at": _iso(order.placed_at),
        "items": sum(line.qty for line in order.lines),
        "total": _money(order.total),
    }


def not_found(order_id: str) -> dict[str, Any]:
    """The one answer for "not yours" and "doesn't exist". Keep them identical."""
    return {"found": False, "order_id": order_id,
            "message": f"I couldn't find order {order_id} on your account."}


def lookup_order(ctx: ToolContext, repo: Repo, order_id: str | None = None) -> dict[str, Any]:
    if order_id is None or not str(order_id).strip():
        orders = repo.list_orders(ctx.customer_id)
        return mask_pii({
            "found": bool(orders),
            "orders": [_order_summary(o) for o in orders[:RECENT_LIMIT]],
            "total_orders": len(orders),
        })

    normalized = normalize_order_id(str(order_id))
    if normalized is None:
        return {"found": False, "message": "Order numbers look like O-12345. Please check the number."}

    order = repo.get_order(ctx.customer_id, normalized)
    if order is None:
        return not_found(normalized)
    return mask_pii({"found": True, "order": _order_detail(order)})
