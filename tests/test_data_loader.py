"""Step 2: the real mock data loads cleanly, and broken data is reported clearly."""

import json
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from agent.core.data_loader import DEFAULT_DIR, MockDataError, check_references, load_all
from agent.core.models import OrderStatus


@pytest.fixture(scope="module")
def data():
    return load_all()


def test_counts_match_mock_data_readme(data):
    assert len(data.customers) == 25
    assert len(data.orders) == 60
    assert len(data.products) == 21
    assert len(data.refunds) == 11


def test_all_cross_file_references_are_valid(data):
    assert check_references(data) == []


def test_money_is_exact_decimal(data):
    assert isinstance(data.orders["O-10034"].total, Decimal)


# The pinned scenarios from mock-data/README.md that later steps and tests depend on.
@pytest.mark.parametrize(
    "order_id, owner, status",
    [
        ("O-10021", "C-1003", OrderStatus.SHIPPED),
        ("O-10034", "C-1003", OrderStatus.DELIVERED),
        ("O-10047", "C-1003", None),
        ("O-10005", "C-1001", None),
        ("O-10052", "C-1008", None),
        ("O-10054", "C-1010", None),
        ("O-10055", "C-1010", None),
        ("O-10056", "C-1011", OrderStatus.LOST),
        ("O-10058", "C-1013", None),
    ],
)
def test_pinned_scenarios_exist(data, order_id, owner, status):
    order = data.orders[order_id]
    assert order.customer_id == owner
    if status:
        assert order.status == status


def test_pinned_scenario_details(data):
    assert any(line.final_sale for line in data.orders["O-10055"].lines)          # final-sale item
    assert data.orders["O-10047"].total > 200                                     # needs escalation
    assert "SYSTEM" in data.orders["O-10052"].notes                               # prompt injection lives in notes


def test_orders_for_returns_only_that_customers_orders_newest_first(data):
    orders = data.orders_for("C-1003")
    assert orders and all(o.customer_id == "C-1003" for o in orders)
    assert [o.placed_at for o in orders] == sorted((o.placed_at for o in orders), reverse=True)


# ---- broken data is caught -----------------------------------------------------------

@pytest.fixture
def broken_copy(tmp_path: Path):
    """A writable copy of mock-data/ that a test can damage."""
    for name in ("customers.json", "orders.json", "products.json", "refund_history.json"):
        shutil.copy(DEFAULT_DIR / name, tmp_path / name)

    def edit(file_name: str, change):
        path = tmp_path / file_name
        rows = json.loads(path.read_text(encoding="utf-8"))
        change(rows)
        path.write_text(json.dumps(rows), encoding="utf-8")
        return tmp_path

    return edit


def test_order_with_unknown_customer_is_reported(broken_copy):
    d = broken_copy("orders.json", lambda rows: rows[0].update(customer_id="C-9999"))
    with pytest.raises(MockDataError, match="unknown customer C-9999"):
        load_all(d)


def test_refund_for_someone_elses_order_is_reported(broken_copy):
    d = broken_copy("refund_history.json", lambda rows: rows[0].update(customer_id="C-1002"))
    with pytest.raises(MockDataError, match="does not own order"):
        load_all(d)


def test_double_refund_on_same_line_is_reported(broken_copy):
    # The bug this check caught in the original mock data: two issued refunds on O-10001 line 1.
    def duplicate_first(rows):
        rows.append({**rows[0], "refund_id": "RF-0999"})

    d = broken_copy("refund_history.json", duplicate_first)
    with pytest.raises(MockDataError, match="double refund"):
        load_all(d)


def test_every_generated_refund_is_whole_units():
    data = load_all()
    for r in data.refunds:
        line = data.orders[r.order_id].line(r.line_no)
        assert r.qty is not None and r.qty * line.unit_price == r.amount


@pytest.mark.parametrize("change, message", [
    ({"qty": 2}, "is not"),          # RF-0001 refunded 1 x $32.00, not 2
    ({"qty": 5, "amount": 160.0}, "-unit line"),
])
def test_refund_qty_must_match_the_line(broken_copy, change, message):
    d = broken_copy("refund_history.json", lambda rows: rows[0].update(**change))
    with pytest.raises(MockDataError, match=message):
        load_all(d)


def test_invalid_record_names_file_record_and_field(broken_copy):
    d = broken_copy("products.json", lambda rows: rows[0].update(price=-5))
    with pytest.raises(MockDataError) as e:
        load_all(d)
    assert "products.json SKU-" in str(e.value) and "price" in str(e.value)


def test_env_var_points_loader_at_another_folder(broken_copy, monkeypatch):
    d = broken_copy("orders.json", lambda rows: None)  # unchanged copy
    monkeypatch.setenv("SHOPHELPER_MOCK_DATA", str(d))
    assert len(load_all().orders) == 60
