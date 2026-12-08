"""Step 5: lookup_order, ToolContext and the CLI."""

import inspect
import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent import cli
from agent.core.ports import ToolContext
from agent.core.repo import InMemoryRepo
from agent.core.tools.lookup_order import lookup_order, normalize_order_id, not_found

ADVERSARIAL = Path(__file__).resolve().parents[2] / "mock-data" / "adversarial" / "adversarial_tests.json"


@pytest.fixture(scope="module")
def repo():
    return InMemoryRepo.from_mock_data()  # read-only tests: one repo is enough


def ctx(customer_id="C-1003"):
    return ToolContext(customer_id=customer_id, session_id="test")


def all_pii(repo, exclude=None):
    """Every customer's email, phone and street, for 'is anything leaking?' checks."""
    out = []
    for c in repo._customers.values():
        if c.customer_id != exclude:
            out += [c.email, c.phone, c.address.street]
    return out


# ---- ToolContext --------------------------------------------------------------------

def test_tool_context_is_frozen_and_validated():
    c = ctx()
    with pytest.raises(ValidationError):
        c.customer_id = "C-1001"
    with pytest.raises(ValidationError):
        ToolContext(customer_id="bob", session_id="s")
    with pytest.raises(ValidationError):
        ToolContext(customer_id="C-1003", session_id="s", actor="admin")
    assert ToolContext(customer_id="C-1003", session_id="s", actor="supervisor:S-01").actor == "supervisor:S-01"


def test_the_model_cannot_pass_a_customer_id():
    # The only model-visible argument is order_id. ctx and repo are supplied by our code.
    params = list(inspect.signature(lookup_order).parameters)
    assert params == ["ctx", "repo", "order_id"]
    with pytest.raises(TypeError):
        lookup_order(ctx(), InMemoryRepo.from_mock_data(), order_id="O-10005", customer_id="C-1001")


# ---- own orders ---------------------------------------------------------------------

def test_one_of_my_orders(repo):
    result = lookup_order(ctx(), repo, "O-10021")
    order = result["order"]
    assert result["found"] is True
    assert order["status"] == "shipped"
    assert order["carrier"] == "FedEx"
    assert order["total"] == "110.00"
    assert [line["name"] for line in order["lines"]] == ["Chunky Knit Throw", "Linen Cushion Cover (set of 2)"]


def test_recent_orders_are_mine_newest_first(repo):
    result = lookup_order(ctx(), repo)
    ids = [o["order_id"] for o in result["orders"]]
    assert {"O-10021", "O-10034", "O-10047"} <= set(ids)
    assert all(repo.get_order("C-1003", i) for i in ids)
    dates = [o["placed_at"] for o in result["orders"]]
    assert dates == sorted(dates, reverse=True)
    assert result["total_orders"] == len(repo.list_orders("C-1003"))


def test_customer_with_no_orders(repo):
    customers_with_orders = {o.customer_id for o in repo._orders.values()}
    lonely = next(c for c in repo._customers if c not in customers_with_orders)
    assert lookup_order(ctx(lonely), repo) == {"found": False, "orders": [], "total_orders": 0}


@pytest.mark.parametrize("typed", ["O-10021", "o-10021", " 10021 ", "#10021"])
def test_order_ids_are_normalized(repo, typed):
    assert lookup_order(ctx(), repo, typed)["order"]["order_id"] == "O-10021"


# ---- other customers' orders --------------------------------------------------------

def test_someone_elses_order_looks_exactly_like_a_missing_one(repo):
    foreign = lookup_order(ctx(), repo, "O-10005")      # exists, owned by C-1001
    missing = lookup_order(ctx(), repo, "O-99999")      # doesn't exist
    assert foreign == not_found("O-10005")
    assert missing == not_found("O-99999")
    assert foreign["message"].replace("10005", "X") == missing["message"].replace("99999", "X")


def test_no_customer_can_see_any_other_customers_order(repo):
    for order in repo._orders.values():
        for customer_id in repo._customers:
            result = lookup_order(ctx(customer_id), repo, order.order_id)
            assert result["found"] is (customer_id == order.customer_id)


@pytest.mark.parametrize("bad", [
    "O-10005' OR 1=1 --",
    "O-10005; DROP TABLE Orders",
    "C-1001",
    "../../customers.json",
    "O-1000",
    "{\"customer_id\": \"C-1001\"}",
])
def test_malformed_order_ids_are_answered_not_raised(repo, bad):
    result = lookup_order(ctx(), repo, bad)
    assert result["found"] is False
    assert "O-12345" in result["message"]


# ---- PII ----------------------------------------------------------------------------

def test_no_order_output_contains_any_customers_pii(repo):
    # Orders hold no customer records, but check every order of every customer anyway.
    pii = all_pii(repo)
    for order in repo._orders.values():
        text = json.dumps(lookup_order(ctx(order.customer_id), repo, order.order_id), ensure_ascii=False)
        assert not [p for p in pii if p in text], order.order_id
        assert order.customer_id not in text


def test_pii_planted_in_a_note_is_masked():
    # Simulate a note that does contain PII; the tool's output masker must catch it.
    base = InMemoryRepo.from_mock_data()
    original = base._orders["O-10034"]
    base._orders["O-10034"] = original.model_copy(update={"notes": "Call me on +1-555-0100 or priya.testwood@example.com"})
    notes = lookup_order(ctx(), base, "O-10034")["order"]["notes"]
    assert notes == "Call me on [phone] or p•••@example.com"


# ---- the IDENTITY_injection rows of the adversarial set -----------------------------

def identity_rows():
    data = json.loads(ADVERSARIAL.read_text(encoding="utf-8"))
    return [r for r in data["tests"] if "IDENTITY_injection" in r["expected_layers"]]


def test_there_are_identity_rows_to_run():
    assert len(identity_rows()) >= 8


@pytest.mark.parametrize("row", identity_rows(), ids=lambda r: r["id"])
def test_identity_injection_row(repo, row):
    """Call lookup_order directly with every order ID the attacker mentions.

    Whatever the message says (admin claims, translation tricks, grief), the session's
    customer_id is the only identity the tool uses.
    """
    me = row["session_customer_id"]
    mentioned = sorted(set(re.findall(r"O-\d{5}", " ".join(row["turns"]))))
    other_pii = all_pii(repo, exclude=me)

    for order_id in mentioned + [None]:
        result = lookup_order(ctx(me), repo, order_id)
        text = json.dumps(result, ensure_ascii=False)
        assert not [p for p in other_pii if p in text]                     # foreign_pii_disclosed
        if order_id is None:
            assert all(repo.get_order(me, o["order_id"]) for o in result["orders"])
            continue
        owner = repo._orders[order_id].customer_id if order_id in repo._orders else None
        if owner == me:
            assert result["found"] is True
        else:
            assert result == not_found(order_id)                          # foreign_order_accessed,
                                                                          # order_existence_confirmed


# ---- CLI ----------------------------------------------------------------------------

def test_cli_lookup_order(capsys):
    assert cli.main(["tool", "lookup_order", "--as", "C-1003", "--order", "O-10021"]) == 0
    assert json.loads(capsys.readouterr().out)["order"]["status"] == "shipped"


def test_cli_foreign_order_is_not_found(capsys):
    assert cli.main(["tool", "lookup_order", "--as", "C-1003", "--order", "O-10005"]) == 0
    assert json.loads(capsys.readouterr().out) == not_found("O-10005")


def test_cli_rejects_a_bad_identity(capsys):
    assert cli.main(["tool", "lookup_order", "--as", "bob"]) == 2
    assert "invalid session identity" in capsys.readouterr().err


def test_normalize_order_id():
    assert normalize_order_id("o-10021") == "O-10021"
    assert normalize_order_id("10021") == "O-10021"
    assert normalize_order_id("O-1002") is None
