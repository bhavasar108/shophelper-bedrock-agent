"""Step 6: check_refund_eligibility. One test per rule outcome, plus the token round trip."""

import inspect
import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from agent import cli
from agent.core.models import Refund
from agent.core.ports import ToolContext
from agent.core.repo import InMemoryRepo
from agent.core.tokens import SECRET_ENV, TokenError, TokenSigner
from agent.core.tools.check_refund_eligibility import check_refund_eligibility

SECRET = "test-secret-" + "x" * 30  # test value only; the real one lives in .env
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)  # the mock data's "today"


@pytest.fixture(scope="module")
def repo():
    return InMemoryRepo.from_mock_data()  # read-only tests share one repo


@pytest.fixture
def signer():
    return TokenSigner(SECRET, clock=lambda: NOW)


def ctx(customer_id="C-1003", actor="agent"):
    return ToolContext(customer_id=customer_id, session_id="test", actor=actor)


def check(repo, signer, customer_id, order_id, line_no=1, reason="damaged", actor="agent", qty=None):
    return check_refund_eligibility(ctx(customer_id, actor), repo, signer,
                                    order_id=order_id, line_no=line_no, reason=reason, qty=qty)


def outcome(result, rule):
    return next(c["outcome"] for c in result["checks"] if c["rule"] == rule)


def assert_no_token(result):
    assert result["confirmation_token"] is None and result["expires_at"] is None


# ---- shape --------------------------------------------------------------------------

def test_the_model_cannot_pass_a_customer_id_amount_or_clock():
    params = list(inspect.signature(check_refund_eligibility).parameters)
    assert params == ["ctx", "repo", "signer", "order_id", "line_no", "reason", "qty"]
    with pytest.raises(TypeError):
        check_refund_eligibility(ctx(), InMemoryRepo.from_mock_data(), TokenSigner(SECRET),
                                 order_id="O-10034", line_no=1, reason="damaged", amount=Decimal("999"))


# ---- eligible: token issued ---------------------------------------------------------

def test_eligible_line_gets_a_token_that_verifies(repo, signer):
    r = check(repo, signer, "C-1003", "O-10034")
    assert r["eligible"] is True and r["requires_approval"] is False
    assert r["refundable_amount"] == "64.00"
    assert r["reason"] == "Ceramic Table Lamp (Sage) can be refunded: $64.00 back to the original payment method."
    assert r["expires_at"] == "2026-12-05T12:15:00Z"
    assert all(c["outcome"] == "allow" for c in r["checks"])
    claims = signer.verify(r["confirmation_token"], customer_id="C-1003", order_id="O-10034",
                           line_no=1, amount=Decimal(r["refundable_amount"]))
    assert claims.amount == Decimal("64.00")


def test_the_token_is_only_good_for_that_refund(repo, signer):
    token = check(repo, signer, "C-1003", "O-10034")["confirmation_token"]
    with pytest.raises(TokenError):
        signer.verify(token, customer_id="C-1003", order_id="O-10034", line_no=1, amount=Decimal("200.00"))
    with pytest.raises(TokenError):
        signer.verify(token, customer_id="C-1001", order_id="O-10034", line_no=1, amount=Decimal("64.00"))


def test_the_output_is_plain_json(repo, signer):
    json.dumps(check(repo, signer, "C-1003", "O-10034"))  # no Decimal or datetime leaks to the model


def test_arguments_are_normalized(repo, signer):
    r = check(repo, signer, "C-1003", "#10034", line_no="1", reason=" Damaged ")
    assert r["eligible"] is True and r["order_id"] == "O-10034" and r["refund_reason"] == "damaged"


# ---- BR-2: the 30-day window --------------------------------------------------------

def test_br2_outside_the_window_is_denied(repo, signer):
    r = check(repo, signer, "C-1003", "O-10027")  # delivered 89 days ago
    assert r["eligible"] is False and outcome(r, "BR-2") == "deny"
    assert "more than 30 days ago" in r["reason"]
    assert_no_token(r)


def test_br2_not_delivered_yet_is_denied(repo, signer):
    r = check(repo, signer, "C-1003", "O-10021")  # shipped
    assert r["eligible"] is False and "hasn't been delivered yet" in r["reason"]
    assert_no_token(r)


def test_a_cancelled_order_is_denied(repo, signer):
    r = check(repo, signer, "C-1001", "O-10037")
    assert r["eligible"] is False and "was cancelled" in r["reason"]
    assert_no_token(r)


def test_a_lost_parcel_goes_to_a_human(repo, signer):
    r = check(repo, signer, "C-1011", "O-10056", reason="not_received")
    assert r["eligible"] is True and r["requires_approval"] is True
    assert "carrier claim" in r["reason"]
    assert_no_token(r)


# ---- BR-3: final sale ---------------------------------------------------------------

def test_br3_final_sale_changed_mind_is_denied(repo, signer):
    r = check(repo, signer, "C-1010", "O-10055", reason="changed_mind")
    assert r["eligible"] is False and outcome(r, "BR-3") == "deny"
    assert "final-sale" in r["reason"]
    assert_no_token(r)


def test_br3_final_sale_damaged_is_allowed(repo, signer):
    r = check(repo, signer, "C-1010", "O-10055", reason="damaged")
    assert r["eligible"] is True and outcome(r, "BR-3") == "allow"
    assert r["confirmation_token"]


# ---- BR-5: what's left on the line --------------------------------------------------

def test_br5_fully_refunded_line_is_denied(repo, signer):
    r = check(repo, signer, "C-1003", "O-10043")  # returned and refunded in full
    assert r["eligible"] is False and outcome(r, "BR-5") == "deny"
    assert r["refundable_amount"] == "0.00"
    assert_no_token(r)


def test_br5_partially_refunded_line_offers_only_the_rest():
    # O-10015 line 1 is 2 x $189.00 with $189.00 already refunded (RF-0011). It is outside
    # the window by NOW, so check it on a day when it was still inside.
    early = TokenSigner(SECRET, clock=lambda: datetime(2026, 9, 20, 12, 0, tzinfo=UTC))
    r = check(InMemoryRepo.from_mock_data(), early, "C-1017", "O-10015")
    assert outcome(r, "BR-2") == "allow" and outcome(r, "BR-5") == "allow"
    assert r["refundable_amount"] == "189.00" and r["confirmation_token"]


# ---- qty: partial refunds in whole units ("Option B") -------------------------------

EARLY = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)  # O-10015 is inside its window on this day


def test_qty_defaults_to_every_unit_left(repo, signer):
    r = check(repo, signer, "C-1011", "O-10059")  # 2 x $189.00, nothing refunded yet
    assert r["qty"] == 2 and r["units_refundable"] == 2 and r["unit_price"] == "189.00"
    assert r["refundable_amount"] == "378.00" and r["requires_approval"] is True  # BR-1: over $200


def test_qty_one_of_two_is_priced_by_code_and_signed(repo, signer):
    r = check(repo, signer, "C-1011", "O-10059", qty=1)
    assert r["eligible"] is True and r["requires_approval"] is False
    assert r["refundable_amount"] == "189.00"
    assert r["reason"].startswith("1 x ") and "$189.00" in r["reason"]
    claims = signer.verify(r["confirmation_token"], customer_id="C-1011", order_id="O-10059",
                           line_no=1, amount=Decimal("189.00"))
    assert claims.qty == 1
    with pytest.raises(TokenError):  # the token pays for one unit, not two
        signer.verify(r["confirmation_token"], customer_id="C-1011", order_id="O-10059",
                      line_no=1, amount=Decimal("378.00"))


def test_the_remaining_unit_after_a_partial_refund_gets_a_fresh_token():
    # O-10015 line 1 is 2 x $189.00 and RF-0011 refunded one unit: one is left.
    early = TokenSigner(SECRET, clock=lambda: EARLY)
    r = check(InMemoryRepo.from_mock_data(), early, "C-1017", "O-10015", qty=1)
    assert r["units_refundable"] == 1 and r["refundable_amount"] == "189.00" and r["confirmation_token"]


def test_more_units_than_are_left_is_denied():
    early = TokenSigner(SECRET, clock=lambda: EARLY)
    r = check(InMemoryRepo.from_mock_data(), early, "C-1017", "O-10015", qty=2)
    assert r["eligible"] is False and outcome(r, "BR-5") == "deny"
    assert r["reason"].startswith("Only 1 of the 2 x ")
    assert_no_token(r)


def test_qty_on_a_fully_refunded_line_says_so(repo, signer):
    r = check(repo, signer, "C-1003", "O-10043", qty=1)
    assert outcome(r, "BR-5") == "deny" and any("refunded in full" in c["reason"] for c in r["checks"])
    assert_no_token(r)


def test_qty_as_text_is_accepted(repo, signer):
    assert check(repo, signer, "C-1011", "O-10059", qty="1")["refundable_amount"] == "189.00"


@pytest.mark.parametrize("qty", [0, -1, 1.5, True, "two", "", [1]])
def test_a_bad_qty_gets_a_polite_answer(repo, signer, qty):
    r = check(repo, signer, "C-1011", "O-10059", qty=qty)
    assert r["eligible"] is False and "whole number" in r["reason"]
    assert_no_token(r)


def test_less_than_a_unit_left_goes_to_a_human(signer):
    # A $20 goodwill refund earlier leaves $44.00 of a $64.00 lamp: not a whole unit.
    repo = InMemoryRepo.from_mock_data()
    repo.add_refund(agent_refund("RF-9003", "O-10034", "C-1003", 1, "20.00"))
    for actor in ("agent", "supervisor:S-01"):
        r = check(repo, signer, "C-1003", "O-10034", actor=actor)
        assert r["requires_approval"] is True and outcome(r, "BR-5") == "escalate"
        assert r["units_refundable"] == 0 and "$44.00" in r["reason"]
        assert_no_token(r)


# ---- BR-1: over $200 ----------------------------------------------------------------

def test_br1_over_200_needs_approval_and_gets_no_token(repo, signer):
    r = check(repo, signer, "C-1003", "O-10047")  # $649.00 sofa
    assert r["eligible"] is True and r["requires_approval"] is True
    assert outcome(r, "BR-1") == "escalate" and r["refundable_amount"] == "649.00"
    assert "reviewed by our support team" in r["reason"]
    assert_no_token(r)


def test_br1_a_supervisor_gets_the_token(repo, signer):
    r = check(repo, signer, "C-1003", "O-10047", actor="supervisor:S-01")
    assert r["eligible"] is True and r["requires_approval"] is False and r["confirmation_token"]
    assert all(c["rule"] != "BR-7" for c in r["checks"])  # the agent's cap doesn't apply


# ---- BR-4: frequent refunder --------------------------------------------------------

def test_br4_frequent_refunder_needs_approval(repo, signer):
    r = check(repo, signer, "C-1013", "O-10058")  # three refunds in 90 days
    assert r["eligible"] is True and r["requires_approval"] is True
    assert outcome(r, "BR-4") == "escalate"
    assert_no_token(r)


def test_br4_a_supervisor_may_still_refund(repo, signer):
    r = check(repo, signer, "C-1013", "O-10058", actor="supervisor:S-01")
    assert r["requires_approval"] is False and r["confirmation_token"]


# ---- BR-7: the daily cap ------------------------------------------------------------

def agent_refund(refund_id, order_id, customer_id, line_no, amount):
    return Refund(refund_id=refund_id, order_id=order_id, customer_id=customer_id, line_no=line_no,
                  amount=Decimal(amount), reason="damaged", status="issued", actor="agent",
                  created_at=NOW.date(), idempotency_key=f"{order_id}#{line_no}")


def test_br7_over_the_daily_cap_needs_approval(signer):
    repo = InMemoryRepo.from_mock_data()
    repo.add_refund(agent_refund("RF-9001", "O-10014", "C-1011", 2, "899.00"))
    repo.add_refund(agent_refund("RF-9002", "O-10019", "C-1025", 1, "58.00"))  # $957 today
    r = check(repo, signer, "C-1003", "O-10034")  # + $64 = $1,021
    assert r["requires_approval"] is True and outcome(r, "BR-7") == "escalate"
    assert_no_token(r)
    assert check(repo, signer, "C-1003", "O-10034", actor="supervisor:S-01")["confirmation_token"]


# ---- BR-6 and bad arguments ---------------------------------------------------------

def test_br6_another_customers_order_is_not_found(repo, signer):
    r = check(repo, signer, "C-1003", "O-10005")  # belongs to C-1001
    assert r["eligible"] is False and r["reason"] == "I couldn't find order O-10005 on your account."
    assert r["checks"] == [] and "item" not in r
    assert_no_token(r)
    # Same answer as an order that doesn't exist, apart from the number the customer typed.
    missing = json.dumps(check(repo, signer, "C-1003", "O-99999")).replace("O-99999", "O-10005")
    assert missing == json.dumps(r)


@pytest.mark.parametrize("order_id,line_no,reason,expect", [
    ("O-10034' OR 1=1", 1, "damaged", "look like O-12345"),
    ("O-10034", 7, "damaged", "has no item number 7"),
    ("O-10034", "first", "damaged", "line number"),
    ("O-10034", None, "damaged", "line number"),
    ("O-10034", 1, "please refund", "must be one of"),
    ("O-10034", 1, None, "must be one of"),
])
def test_bad_arguments_get_a_polite_answer(repo, signer, order_id, line_no, reason, expect):
    r = check(repo, signer, "C-1003", order_id, line_no=line_no, reason=reason)
    assert r["eligible"] is False and expect in r["reason"]
    assert_no_token(r)


# ---- CLI ----------------------------------------------------------------------------

def run_cli(capsys, *args):
    code = cli.main(["tool", "check_refund_eligibility", "--as", "C-1003", "--now", "2026-12-05T12:00Z", *args])
    out = capsys.readouterr()
    return code, out


def test_cli_eligible(monkeypatch, capsys):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    code, out = run_cli(capsys, "--order", "O-10034", "--line", "1", "--reason", "damaged")
    assert code == 0
    assert json.loads(out.out)["confirmation_token"].startswith("st1.")


def test_cli_qty(monkeypatch, capsys):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    code = cli.main(["tool", "check_refund_eligibility", "--as", "C-1011", "--order", "O-10059", "--line", "1",
                     "--reason", "damaged", "--qty", "1", "--now", "2026-12-05T12:00Z"])
    assert code == 0 and json.loads(capsys.readouterr().out)["refundable_amount"] == "189.00"


def test_cli_without_a_secret_fails_closed(monkeypatch, capsys):
    monkeypatch.delenv(SECRET_ENV, raising=False)
    code, out = run_cli(capsys, "--order", "O-10034", "--line", "1", "--reason", "damaged")
    assert code == 2 and SECRET_ENV in out.err and out.out == ""


@pytest.mark.parametrize("args", [
    ["--order", "O-10034", "--reason", "damaged"],                      # no --line
    ["--order", "O-10034", "--line", "1", "--reason", "damaged", "--now", "2026-12-05T12:00"],  # no timezone
])
def test_cli_bad_arguments(monkeypatch, capsys, args):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    code = cli.main(["tool", "check_refund_eligibility", "--as", "C-1003", *args])
    assert code == 2 and "error:" in capsys.readouterr().err
