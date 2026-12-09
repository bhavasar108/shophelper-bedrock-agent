"""Loads mock-data/ into the domain models (Phase 1, Step 2).

Two layers of checking happen here:
1. Each record is validated by its Pydantic model (types, formats, totals).
2. check_references() checks the links *between* files: every order belongs to a real
   customer, every order line and refund points at something that exists, and a refund's
   customer matches the order's owner.

Usage:
    from agent.core.data_loader import load_all
    data = load_all()                    # raises MockDataError if anything is wrong
    data.orders["O-10034"].lines[0].line_total
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from agent.core.models import Customer, Order, Product, Refund

DEFAULT_DIR = Path(__file__).resolve().parents[2] / "mock-data"


class MockDataError(Exception):
    """The mock data is invalid. The message lists every problem found."""


@dataclass(frozen=True)
class MockData:
    customers: dict[str, Customer]
    orders: dict[str, Order]
    products: dict[str, Product]
    refunds: list[Refund] = field(default_factory=list)

    def orders_for(self, customer_id: str) -> list[Order]:
        return sorted(
            (o for o in self.orders.values() if o.customer_id == customer_id),
            key=lambda o: o.placed_at,
            reverse=True,
        )

    def refunds_for(self, order_id: str, line_no: int | None = None) -> list[Refund]:
        return [
            r for r in self.refunds
            if r.order_id == order_id and (line_no is None or r.line_no == line_no)
        ]


def data_dir() -> Path:
    """mock-data/ in the repo, or SHOPHELPER_MOCK_DATA if set (handy for tests)."""
    return Path(os.environ.get("SHOPHELPER_MOCK_DATA", DEFAULT_DIR))


def _read(path: Path) -> list[dict]:
    # parse_float=Decimal: money never passes through a binary float
    with path.open(encoding="utf-8") as f:
        return json.load(f, parse_float=Decimal)


def _parse(model: type, rows: list[dict], file_name: str, problems: list[str]) -> list:
    items = []
    adapter = TypeAdapter(model)
    for i, row in enumerate(rows):
        try:
            items.append(adapter.validate_python(row))
        except ValidationError as e:
            first = e.errors()[0]
            where = ".".join(str(p) for p in first["loc"]) or "(record)"
            ident = next((row[k] for k in row if k.endswith("_id") or k == "sku"), f"row {i}")
            problems.append(f"{file_name} {ident}: {where}: {first['msg']}")
    return items


def _index(items: list, key: str, file_name: str, problems: list[str]) -> dict:
    out = {}
    for item in items:
        k = getattr(item, key)
        if k in out:
            problems.append(f"{file_name}: duplicate {key} {k}")
        out[k] = item
    return out


def check_references(data: MockData) -> list[str]:
    """Return a list of broken links between files (empty list = all good)."""
    problems: list[str] = []
    for o in data.orders.values():
        if o.customer_id not in data.customers:
            problems.append(f"order {o.order_id}: unknown customer {o.customer_id}")
        for line in o.lines:
            product = data.products.get(line.sku)
            if product is None:
                problems.append(f"order {o.order_id} line {line.line_no}: unknown sku {line.sku}")
            elif product.final_sale != line.final_sale:
                problems.append(f"order {o.order_id} line {line.line_no}: final_sale differs from product {line.sku}")
    seen_keys: dict[str, str] = {}
    for r in data.refunds:
        if r.status == "issued":
            if r.idempotency_key in seen_keys:
                problems.append(f"refund {r.refund_id}: same idempotency_key as {seen_keys[r.idempotency_key]} (double refund)")
            seen_keys[r.idempotency_key] = r.refund_id
        order = data.orders.get(r.order_id)
        if order is None:
            problems.append(f"refund {r.refund_id}: unknown order {r.order_id}")
            continue
        if r.customer_id != order.customer_id:
            problems.append(f"refund {r.refund_id}: customer {r.customer_id} does not own order {r.order_id}")
        line = order.line(r.line_no)
        if line is None:
            problems.append(f"refund {r.refund_id}: order {r.order_id} has no line {r.line_no}")
        else:
            if r.qty is not None and r.qty * line.unit_price != r.amount:
                problems.append(f"refund {r.refund_id}: {r.qty} x {line.unit_price} is not {r.amount}")
            if r.qty is not None and r.qty > line.qty:
                problems.append(f"refund {r.refund_id}: refunds {r.qty} units of a {line.qty}-unit line")
            refunded = sum((x.amount for x in data.refunds_for(r.order_id, r.line_no) if x.status == "issued"), Decimal(0))
            if refunded > line.line_total:
                problems.append(f"refund {r.refund_id}: refunds on {r.order_id} line {r.line_no} exceed what was paid")
    return problems


def load_all(directory: Path | None = None) -> MockData:
    """Load and validate every mock-data file. Raises MockDataError listing all problems."""
    d = Path(directory) if directory else data_dir()
    problems: list[str] = []

    customers = _parse(Customer, _read(d / "customers.json"), "customers.json", problems)
    products = _parse(Product, _read(d / "products.json"), "products.json", problems)
    orders = _parse(Order, _read(d / "orders.json"), "orders.json", problems)
    refunds = _parse(Refund, _read(d / "refund_history.json"), "refund_history.json", problems)

    data = MockData(
        customers=_index(customers, "customer_id", "customers.json", problems),
        orders=_index(orders, "order_id", "orders.json", problems),
        products=_index(products, "sku", "products.json", problems),
        refunds=refunds,
    )
    if not problems:  # only check links once every record parsed
        problems.extend(check_references(data))
    if problems:
        raise MockDataError(f"{len(problems)} problem(s) in {d}:\n  " + "\n  ".join(problems))
    return data
