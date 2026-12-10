"""Step 8: the AWS Context stub, and terms.json kept honest against the SPEC and the code."""

import json
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from agent import cli
from agent.core.context_stub import GLOSSARY_LIMIT, ContextStub, Term, normalize_name
from agent.core.models import Order, OrderLine, OrderStatus, Product, Refund, RuleId
from agent.core.policy import rules

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def stub():
    return ContextStub.load()


def spec_rule_ids() -> set[str]:
    """The BR-* rows of the business-rules table in SPEC section 4.5."""
    spec = (ROOT / "docs" / "SPEC.md").read_text(encoding="utf-8")
    section = spec.split("### 4.5", 1)[1].split("\n### ", 1)[0]
    return set(re.findall(r"^\| (BR-\d+) \|", section, re.M))


# ---- terms.json against the SPEC and the code ---------------------------------------

def test_spec_lists_the_seven_rules():
    assert spec_rule_ids() == {r.value for r in RuleId}


def test_every_rule_id_exists_in_the_spec(stub):
    known = spec_rule_ids()
    for term in stub.terms.values():
        assert set(term.rule_ids) <= known, term.name


def test_every_rule_with_a_number_has_a_term(stub):
    covered = {r for t in stub.terms.values() for r in t.rule_ids}
    assert covered == {r.value for r in RuleId} - {"BR-6"}  # BR-6 is identity, not a term


@pytest.mark.parametrize("name, key, expected", [
    ("refund_window", "days", rules.REFUND_WINDOW / timedelta(days=1)),
    ("frequent_refunder", "count", rules.FREQUENT_REFUND_COUNT),
    ("frequent_refunder", "days", rules.FREQUENT_REFUND_PERIOD / timedelta(days=1)),
    ("supervisor_approval_threshold", "amount_usd", rules.SUPERVISOR_THRESHOLD),
    ("daily_refund_cap", "amount_usd", rules.DAILY_AGENT_CAP),
])
def test_parameters_match_the_rules_code(stub, name, key, expected):
    # Change a number in rules.py without changing terms.json (or the other way round) and this fails.
    value = stub.terms[name].parameters[key]
    assert (Decimal(value) if isinstance(expected, Decimal) else value) == expected


def test_order_status_values_match_the_model(stub):
    assert set(stub.terms["order_status"].values) == {s.value for s in OrderStatus}


_TABLES = {"Orders": Order, "Products": Product, "Refunds": Refund}


def test_every_source_exists(stub):
    for term in stub.terms.values():
        for source in term.sources:
            kind, _, ref = source.partition(":")
            if kind == "kb":
                name, _, section = ref.partition("#")
                text = (ROOT / "mock-data" / "kb" / name).read_text(encoding="utf-8")
                assert not section or f"\n## {section}." in text, source
            else:
                assert kind == "dynamodb", source
                table, _, field = ref.partition(".")
                model = _TABLES[table]
                if field.startswith("lines[]."):
                    model, field = OrderLine, field.removeprefix("lines[].")
                assert not field or field in model.model_fields, source


# ---- get, search, glossary ----------------------------------------------------------

@pytest.mark.parametrize("name", ["refund_window", "Refund window", "refund-window", " REFUND_WINDOW "])
def test_get_term_by_any_spelling(stub, name):
    assert stub.get_term(name)["rule_ids"] == ["BR-2"]


def test_an_unknown_term_is_none(stub):
    assert stub.get_term("loyalty_points") is None


def test_normalize_name():
    assert normalize_name("  Daily  refund-CAP ") == "daily_refund_cap"


@pytest.mark.parametrize("query, first", [
    ("final sale", "final_sale"),
    ("customer who refunds a lot", "frequent_refunder"),
    ("how much can still be refunded", "refundable_amount"),
    ("daily cap", "daily_refund_cap"),
    ("order_status", "order_status"),  # asked for by name: first, whatever the score
])
def test_search_terms(stub, query, first):
    results = stub.search_terms(query)
    assert results[0]["name"] == first and len(results) <= 3


def test_search_with_no_match(stub):
    assert stub.search_terms("zebra") == []


def test_glossary_is_short_and_complete(stub):
    text = stub.glossary_for_prompt()
    assert len(text) <= GLOSSARY_LIMIT
    for name in stub.terms:
        assert f"- {name}" in text
    assert "(BR-2)" in text and "processing, shipped" in text


def term(name, **extra):
    return Term(name=name, definition=f"{name} defined.", sources=[], rule_ids=[]).model_copy(update=extra)


def test_a_term_with_values_keeps_its_rule_ids():
    glossary = ContextStub([term("refund_state", values={"open": "o", "paid": "p"}, rule_ids=["BR-5"])]
                           ).glossary_for_prompt()
    assert "- refund_state (BR-5): open, paid." in glossary


def test_duplicate_term_names_are_refused():
    with pytest.raises(ValueError, match="duplicate term name.*refund_window"):
        ContextStub([term("refund_window"), term("final_sale"), term("refund_window")])


def test_search_results_line_up_with_their_terms(stub):
    # Each term found by its own definition: catches any drift between the index and _order.
    for t in stub.terms.values():
        assert stub.search_terms(t.definition, k=1)[0]["name"] == t.name


# ---- CLI ----------------------------------------------------------------------------

def test_cli_context_get(capsys):
    assert cli.main(["context", "get", "refund_window"]) == 0
    assert json.loads(capsys.readouterr().out)["parameters"] == {"days": 30}


def test_cli_context_search_and_glossary(capsys):
    assert cli.main(["context", "search", "--q", "final sale"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["name"] == "final_sale"
    assert cli.main(["context", "glossary"]) == 0
    assert capsys.readouterr().out.startswith("Business terms")


@pytest.mark.parametrize("argv, message", [
    (["context", "get"], "needs a term name"),
    (["context", "get", "nope"], "Known terms"),
    (["context", "search"], "needs --q"),
])
def test_cli_context_errors(capsys, argv, message):
    assert cli.main(argv) == 2 and message in capsys.readouterr().err
