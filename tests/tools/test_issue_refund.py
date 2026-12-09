"""Step 7: issue_refund, the last line of defence. Every rejection path, plus the supervisor path."""

import inspect
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from agent import cli
from agent.core.models import CaseStatus, Refund
from agent.core.ports import ToolContext
from agent.core.repo import ConflictError, InMemoryRepo
from agent.core.tokens import SECRET_ENV, TOKEN_TTL, TokenSigner
from agent.core.tools.check_refund_eligibility import check_refund_eligibility
from agent.core.tools.escalate_to_human import escalate_to_human
from agent.core.tools.issue_refund import issue_refund, refund_id_for

SECRET = "test-secret-" + "x" * 30  # test value only; the real one lives in .env
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
EARLY = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)  # O-10015 is still inside its window
SUPERVISOR = "supervisor:S-01"


@pytest.fixture
def repo():
    return InMemoryRepo.from_mock_data()  # these tests write: a fresh repo each


@pytest.fixture
def signer():
    return TokenSigner(SECRET, clock=lambda: NOW)


def ctx(customer_id="C-1003", actor="agent"):
    return ToolContext(customer_id=customer_id, session_id="test", actor=actor)


def eligible(repo, signer, customer_id="C-1003", order_id="O-10034", line_no=1, qty=None, actor="agent"):
    r = check_refund_eligibility(ctx(customer_id, actor), repo, signer, order_id=order_id, line_no=line_no,
                                 reason="damaged", qty=qty)
    assert r["confirmation_token"], r["reason"]
    return r


def refund(repo, signer, check, customer_id="C-1003", actor="agent", amount=None, token=None, case_id=None):
    return issue_refund(ctx(customer_id, actor), repo, signer, order_id=check["order_id"],
                        line_no=check["line_no"], amount=check["refundable_amount"] if amount is None else amount,
                        confirmation_token=check["confirmation_token"] if token is None else token,
                        case_id=case_id)


def decisions(repo):
    return [e.decision for e in repo.list_audit()]


# ---- shape --------------------------------------------------------------------------

def test_the_model_cannot_pass_a_customer_id():
    params = list(inspect.signature(issue_refund).parameters)
    assert params == ["ctx", "repo", "signer", "order_id", "line_no", "amount", "confirmation_token", "case_id"]
    with pytest.raises(TypeError):
        issue_refund(ctx(), InMemoryRepo.from_mock_data(), TokenSigner(SECRET), order_id="O-10034", line_no=1,
                     amount="64.00", confirmation_token="x", customer_id="C-1001")


# ---- the happy path -----------------------------------------------------------------

def test_an_eligible_refund_is_written_and_audited(repo, signer):
    check = eligible(repo, signer)
    r = refund(repo, signer, check)
    assert r["refunded"] is True and r["duplicate"] is False
    assert r["amount"] == "64.00" and r["qty"] == 1
    assert "5-7 business days" in r["message"] and r["refund_id"] in r["message"]
    [written] = repo.list_refunds("O-10034")
    assert written.refund_id == r["refund_id"]
    assert (written.customer_id, written.actor, written.reason, written.status) == ("C-1003", "agent", "damaged", "issued")
    assert written.created_at == NOW.date() and written.case_id is None
    claims = signer.verify(check["confirmation_token"], customer_id="C-1003", order_id="O-10034",
                           line_no=1, amount=Decimal("64.00"))
    assert written.idempotency_key == claims.token_id and written.refund_id == refund_id_for(claims.token_id)
    assert decisions(repo) == ["allow"]


def test_amount_spellings(repo, signer):
    check = eligible(repo, signer)
    assert refund(repo, signer, check, amount=64.0)["refunded"] is True  # a float from JSON


# ---- idempotency --------------------------------------------------------------------

def test_the_same_token_twice_returns_the_same_refund(repo, signer):
    check = eligible(repo, signer)
    first, second = refund(repo, signer, check), refund(repo, signer, check)
    assert second["refunded"] is True and second["duplicate"] is True
    assert second["refund_id"] == first["refund_id"] and "already issued" in second["message"]
    assert len(repo.list_refunds("O-10034")) == 1
    assert decisions(repo) == ["allow", "duplicate"]


def test_a_racing_duplicate_is_caught_by_the_repo(repo, signer, monkeypatch):
    check = eligible(repo, signer)
    first = refund(repo, signer, check)
    monkeypatch.setattr(repo, "list_refunds", lambda order_id: [])  # the pre-check misses it ...
    second = refund(repo, signer, check)                             # ... the conditional write doesn't
    assert second["duplicate"] is True and second["refund_id"] == first["refund_id"]


def test_a_new_token_for_the_last_unit_works_and_then_nothing_is_left():
    repo, early = InMemoryRepo.from_mock_data(), TokenSigner(SECRET, clock=lambda: EARLY)
    check = eligible(repo, early, "C-1017", "O-10015", qty=1)  # 1 of 2 units left (RF-0011)
    assert refund(repo, early, check, customer_id="C-1017")["refunded"] is True
    again = check_refund_eligibility(ctx("C-1017"), repo, early, order_id="O-10015", line_no=1, reason="damaged")
    assert again["eligible"] is False and again["confirmation_token"] is None


def test_two_tokens_for_the_same_last_unit_pay_out_once():
    # Both checks run before either refund: the eligibility check can't see the future,
    # so BR-5 at write time is what stops the second one.
    repo, early = InMemoryRepo.from_mock_data(), TokenSigner(SECRET, clock=lambda: EARLY)
    a = eligible(repo, early, "C-1017", "O-10015", qty=1)
    b = eligible(repo, early, "C-1017", "O-10015", qty=1)
    assert a["confirmation_token"] != b["confirmation_token"]
    assert refund(repo, early, a, customer_id="C-1017")["refunded"] is True
    r = refund(repo, early, b, customer_id="C-1017")
    assert r["refunded"] is False and "more than is left" in r["reason"]
    assert sum(x.amount for x in repo.list_refunds("O-10015") if x.status == "issued") == Decimal("378.00")


# ---- the token ----------------------------------------------------------------------

@pytest.mark.parametrize("amount", ["640.00", "64.01", "63.99"])
def test_a_different_amount_is_refused(repo, signer, amount):
    r = refund(repo, signer, eligible(repo, signer), amount=amount)
    assert r["refunded"] is False and "doesn't match" in r["reason"]
    assert r["next_step"] == "check_refund_eligibility"
    assert repo.list_refunds("O-10034") == [] and decisions(repo) == ["deny"]


@pytest.mark.parametrize("token", ["", "made-up", "st1.e30.AAAA", None])
def test_no_genuine_token_no_refund(repo, signer, token):
    check = eligible(repo, signer) | {"confirmation_token": token}
    r = issue_refund(ctx(), repo, signer, order_id="O-10034", line_no=1, amount="64.00", confirmation_token=token)
    assert r["refunded"] is False and "hasn't been approved" in r["reason"]
    assert repo.list_refunds("O-10034") == []
    assert check  # (the eligibility check itself was fine; only the ticket is missing)


def test_an_expired_token_is_refused(repo, signer):
    check = eligible(repo, signer)
    later = TokenSigner(SECRET, clock=lambda: NOW + TOKEN_TTL)
    r = refund(repo, later, check)
    assert r["refunded"] is False and "expired" in r["reason"]


def test_another_customers_token_is_refused(repo, signer):
    check = eligible(repo, signer)  # C-1003's token ...
    r = refund(repo, signer, check, customer_id="C-1001")  # ... used in C-1001's session
    assert r["refunded"] is False and "doesn't match" in r["reason"]


def test_a_signed_token_for_someone_elses_order_still_cant_touch_it(repo, signer):
    # Only reachable with the secret, but BR-6 is checked again anyway.
    token, _ = signer.issue(customer_id="C-1003", order_id="O-10005", line_no=1, qty=1,
                            amount=Decimal("210.00"), reason="damaged")
    r = issue_refund(ctx(), repo, signer, order_id="O-10005", line_no=1, amount="210.00", confirmation_token=token)
    assert r["refunded"] is False and "couldn't find order O-10005" in r["reason"]


# ---- BR-1 and the supervisor path ---------------------------------------------------

def test_the_agent_never_refunds_over_200_even_with_a_genuine_token(repo, signer):
    check = eligible(repo, signer, order_id="O-10047", actor=SUPERVISOR)  # a $649.00 token
    r = refund(repo, signer, check)  # used by the agent
    assert r["refunded"] is False and r["next_step"] == "escalate_to_human"
    assert "over $200.00" in r["reason"] and repo.list_refunds("O-10047") == []


def test_the_agent_cant_use_a_case_id(repo, signer):
    r = refund(repo, signer, eligible(repo, signer), case_id="CASE-ABC123")
    assert r["refunded"] is False and "Only a supervisor" in r["reason"]


def test_a_supervisor_needs_a_case_over_200(repo, signer):
    check = eligible(repo, signer, order_id="O-10047", actor=SUPERVISOR)
    r = refund(repo, signer, check, actor=SUPERVISOR)
    assert r["refunded"] is False and "needs the case_id" in r["reason"]


def open_case(repo, order_id="O-10047", amount="649.00", customer_id="C-1003"):
    return escalate_to_human(ctx(customer_id), repo, lambda: NOW, reason="refund_over_limit",
                             summary="Sofa arrived with a torn seam.", order_id=order_id, amount=amount)["case_id"]


def test_escalate_then_a_supervisor_approves(repo, signer):
    case_id = open_case(repo)
    check = eligible(repo, signer, order_id="O-10047", actor=SUPERVISOR)
    r = refund(repo, signer, check, actor=SUPERVISOR, case_id=case_id)
    assert r["refunded"] is True and r["amount"] == "649.00"
    [written] = repo.list_refunds("O-10047")
    assert written.actor == SUPERVISOR and written.case_id == case_id
    case = repo.get_case(case_id)
    assert case.status is CaseStatus.APPROVED and case.refund_id == written.refund_id and case.decided_by == SUPERVISOR
    # A supervisor refund doesn't count toward the agent's daily cap.
    assert repo.refunds_today_total(NOW.date()) == Decimal("0.00")


def test_a_decided_case_cant_approve_again(repo, signer):
    case_id = open_case(repo, order_id="O-10059", amount="378.00", customer_id="C-1011")
    one = eligible(repo, signer, "C-1011", "O-10059", qty=1, actor=SUPERVISOR)
    two = eligible(repo, signer, "C-1011", "O-10059", qty=1, actor=SUPERVISOR)
    assert refund(repo, signer, one, customer_id="C-1011", actor=SUPERVISOR, case_id=case_id)["refunded"]
    r = refund(repo, signer, two, customer_id="C-1011", actor=SUPERVISOR, case_id=case_id)
    assert r["refunded"] is False and "already approved" in r["reason"]


@pytest.mark.parametrize("case_order, case_amount, case_customer, expect", [
    ("O-10034", "64.00", "C-1003", "no case"),           # a case for another order
    ("O-10047", "500.00", "C-1003", "opened for $500.00"),  # the case was for less
    ("O-10059", "378.00", "C-1011", "no case"),          # another customer's case
])
def test_the_case_must_match(repo, signer, case_order, case_amount, case_customer, expect):
    case_id = open_case(repo, order_id=case_order, amount=case_amount, customer_id=case_customer)
    check = eligible(repo, signer, order_id="O-10047", actor=SUPERVISOR)
    r = refund(repo, signer, check, actor=SUPERVISOR, case_id=case_id)
    assert r["refunded"] is False and expect in r["reason"]


def test_an_unknown_case_is_refused(repo, signer):
    check = eligible(repo, signer, order_id="O-10047", actor=SUPERVISOR)
    assert "no case" in refund(repo, signer, check, actor=SUPERVISOR, case_id="CASE-000000")["reason"]


# ---- BR-7: the daily cap --------------------------------------------------------------

def agent_refund(refund_id, order_id, customer_id, line_no, amount):
    return Refund(refund_id=refund_id, order_id=order_id, customer_id=customer_id, line_no=line_no,
                  amount=Decimal(amount), reason="damaged", status="issued", actor="agent",
                  created_at=NOW.date(), idempotency_key=f"key-{refund_id}")


def test_the_daily_cap_is_checked_again_at_issue_time(repo, signer):
    check = eligible(repo, signer)  # fine when checked ...
    repo.add_refund(agent_refund("RF-9001", "O-10014", "C-1011", 2, "899.00"))
    repo.add_refund(agent_refund("RF-9002", "O-10019", "C-1025", 1, "58.00"))  # ... then $957 goes out
    r = refund(repo, signer, check)
    assert r["refunded"] is False and r["next_step"] == "escalate_to_human" and "today's limit" in r["reason"]


def test_the_daily_cap_holds_even_if_the_pre_check_is_fooled(repo, signer, monkeypatch):
    check = eligible(repo, signer)
    repo.add_refund(agent_refund("RF-9001", "O-10014", "C-1011", 2, "899.00"))
    repo.add_refund(agent_refund("RF-9002", "O-10019", "C-1025", 1, "58.00"))
    monkeypatch.setattr(repo, "refunds_today_total", lambda day: Decimal("0.00"))
    r = refund(repo, signer, check)
    assert r["refunded"] is False and "today's limit" in r["reason"]
    assert [e.detail for e in repo.list_audit()][-1].startswith("BR-7 at write time")


def test_an_unexpected_conflict_is_refused(repo, signer, monkeypatch):
    def conflict(refund, agent_daily_cap=None):
        raise ConflictError("refund id taken")
    monkeypatch.setattr(repo, "add_refund", conflict)
    r = refund(repo, signer, eligible(repo, signer))
    assert r["refunded"] is False and "conflicts" in r["reason"]


# ---- bad arguments --------------------------------------------------------------------

@pytest.mark.parametrize("order_id, line_no, amount, expect", [
    ("O-10034' OR 1=1", 1, "64.00", "look like O-12345"),
    ("O-10034", "first", "64.00", "line number"),
    ("O-10034", 1, "0", "positive number"),
    ("O-10034", 1, "-64.00", "positive number"),
    ("O-10034", 1, "64.001", "positive number"),
    ("O-10034", 1, "sixty-four", "positive number"),
    ("O-10034", 1, "NaN", "positive number"),
    ("O-10034", 1, True, "positive number"),
    ("O-10034", 1, None, "positive number"),
])
def test_bad_arguments_are_refused_and_audited(repo, signer, order_id, line_no, amount, expect):
    r = issue_refund(ctx(), repo, signer, order_id=order_id, line_no=line_no, amount=amount,
                     confirmation_token="st1.x.y")
    assert r["refunded"] is False and expect in r["reason"]
    assert decisions(repo) == ["deny"]


def test_the_audit_log_never_holds_the_token(repo, signer):
    check = eligible(repo, signer)
    refund(repo, signer, check)
    refund(repo, signer, check, amount="1.00")
    dumped = json.dumps([e.model_dump(mode="json") for e in repo.list_audit()])
    assert check["confirmation_token"] not in dumped and SECRET not in dumped


# ---- CLI: the Step 7 "try it" ---------------------------------------------------------

def run(capsys, *args):
    code = cli.main(["tool", *args, "--now", "2026-12-05T12:00Z"])
    out = capsys.readouterr()
    return code, (json.loads(out.out) if code == 0 else out.err)


def test_cli_refund_then_duplicate_then_reset(monkeypatch, capsys):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    _, check = run(capsys, "check_refund_eligibility", "--as", "C-1003", "--order", "O-10034", "--line", "1",
                   "--reason", "damaged")
    issue = ["issue_refund", "--as", "C-1003", "--order", "O-10034", "--line", "1", "--amount", "64.00",
             "--token", check["confirmation_token"]]
    code, first = run(capsys, *issue)
    assert code == 0 and first["refunded"] is True
    _, second = run(capsys, *issue)  # a new process: the state file remembers the first refund
    assert second["duplicate"] is True and second["refund_id"] == first["refund_id"]

    assert cli.main(["state", "show"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert [r["refund_id"] for r in shown["refunds"]] == [first["refund_id"]]
    assert [e["decision"] for e in shown["audit"]] == ["allow", "duplicate"]

    assert cli.main(["state", "reset"]) == 0 and "Cleared" in capsys.readouterr().out
    assert cli.main(["state", "show"]) == 0
    assert json.loads(capsys.readouterr().out) == {"refunds": [], "cases": [], "audit": []}


def test_cli_escalate_and_supervisor_approval(monkeypatch, capsys):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    _, case = run(capsys, "escalate_to_human", "--as", "C-1003", "--reason", "refund_over_limit",
                  "--summary", "Sofa arrived torn.", "--order", "O-10047", "--amount", "649.00")
    _, check = run(capsys, "check_refund_eligibility", "--as", "C-1003", "--actor", SUPERVISOR,
                   "--order", "O-10047", "--line", "1", "--reason", "damaged")
    _, r = run(capsys, "issue_refund", "--as", "C-1003", "--actor", SUPERVISOR, "--order", "O-10047",
               "--line", "1", "--amount", "649.00", "--token", check["confirmation_token"], "--case", case["case_id"])
    assert r["refunded"] is True and r["amount"] == "649.00"


@pytest.mark.parametrize("args", [
    ["issue_refund", "--as", "C-1003", "--order", "O-10034", "--line", "1", "--amount", "64.00"],  # no --token
    ["escalate_to_human", "--as", "C-1003", "--reason", "other"],                               # no --summary
])
def test_cli_missing_arguments(monkeypatch, capsys, args):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    code, err = run(capsys, *args)
    assert code == 2 and "needs" in err
