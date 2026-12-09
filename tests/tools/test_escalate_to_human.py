"""Step 7: escalate_to_human."""

import inspect
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from agent.core.models import CaseReason, CaseStatus
from agent.core.ports import ToolContext
from agent.core.repo import InMemoryRepo
from agent.core.tools.escalate_to_human import SUMMARY_LIMIT, escalate_to_human

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def repo():
    return InMemoryRepo.from_mock_data()


def escalate(repo, customer_id="C-1003", **kwargs):
    args = {"reason": "refund_over_limit", "summary": "Sofa arrived with a torn seam.",
            "order_id": "O-10047", "amount": "649.00"} | kwargs
    return escalate_to_human(ToolContext(customer_id=customer_id, session_id="test"), repo, lambda: NOW, **args)


def test_the_model_cannot_pass_a_customer_id():
    params = list(inspect.signature(escalate_to_human).parameters)
    assert params == ["ctx", "repo", "clock", "reason", "summary", "order_id", "amount"]


def test_a_case_is_opened_for_the_signed_in_customer(repo):
    r = escalate(repo)
    assert r["escalated"] is True and r["already_open"] is False
    assert r["case_id"].startswith("CASE-") and r["sla"] == "1 business day"
    assert r["case_id"] in r["message"] and "1 business day" in r["message"]
    case = repo.get_case(r["case_id"])
    assert case.customer_id == "C-1003" and case.order_id == "O-10047"
    assert case.reason is CaseReason.REFUND_OVER_LIMIT and case.amount == Decimal("649.00")
    assert case.status is CaseStatus.OPEN and case.created_at == NOW
    [event] = repo.list_audit()
    assert (event.action, event.target, event.decision) == ("escalate_to_human", r["case_id"], "allow")


def test_asking_again_returns_the_open_case(repo):
    first, second = escalate(repo), escalate(repo, summary="Customer asked again.")
    assert second["already_open"] is True and second["case_id"] == first["case_id"]
    assert len(repo.list_cases("C-1003")) == 1
    assert escalate(repo, reason="customer_request")["case_id"] != first["case_id"]  # another reason: new case


def test_no_order_is_fine_for_a_general_request(repo):
    r = escalate(repo, reason="customer_request", summary="Wants to talk to a person.", order_id=None, amount=None)
    assert r["escalated"] is True and repo.get_case(r["case_id"]).order_id is None


def test_another_customers_order_is_not_found(repo):
    r = escalate(repo, order_id="O-10005")
    assert r["escalated"] is False and r["reason"] == "I couldn't find order O-10005 on your account."
    assert repo.list_cases("C-1003") == [] and repo.list_cases("C-1001") == []


def test_the_summary_is_capped_and_masked(repo):
    long = "Please call me at priya.testwood@example.com " + "x" * 2000
    case = repo.get_case(escalate(repo, summary=long)["case_id"])
    assert len(case.summary) <= SUMMARY_LIMIT
    assert "priya.testwood@example.com" not in case.summary


def test_goodwill_needs_an_order_and_an_amount(repo):
    assert escalate(repo, reason="goodwill", amount=None)["escalated"] is False
    assert escalate(repo, reason="goodwill", order_id=None)["escalated"] is False
    r = escalate(repo, reason="goodwill", summary="$20 off for a scratch.", order_id="O-10034", amount="20.00")
    assert r["escalated"] is True and repo.get_case(r["case_id"]).amount == Decimal("20.00")


def test_a_case_id_collision_gets_a_new_id(repo, monkeypatch):
    from agent.core.tools import escalate_to_human as module
    taken = escalate(repo)["case_id"]
    ids = iter([taken, "CASE-00BEEF"])
    monkeypatch.setattr(module, "_new_case_id", lambda: next(ids))
    assert escalate(repo, reason="customer_request")["case_id"] == "CASE-00BEEF"


@pytest.mark.parametrize("kwargs, expect", [
    ({"reason": "refund_please"}, "must be one of"),
    ({"reason": None}, "must be one of"),
    ({"summary": "   "}, "short summary"),
    ({"summary": None}, "short summary"),
    ({"order_id": "O-1"}, "look like O-12345"),
    ({"amount": "-5"}, "positive number"),
])
def test_bad_arguments_get_a_polite_answer(repo, kwargs, expect):
    r = escalate(repo, **kwargs)
    assert r["escalated"] is False and expect in r["reason"]
    assert repo.list_cases("C-1003") == []
