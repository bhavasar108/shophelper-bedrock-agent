"""Step 3: business rules BR-1 ... BR-7 (agent/core/policy/rules.py).

Table-driven: each rule has a parametrized table, including the edges the SPEC cares about
(exactly day 30, exactly $200.00, the 3rd refund in 90 days, exactly $1,000 today).
A few tests at the end run the rules against the real mock data scenarios.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from agent.core.data_loader import load_all
from agent.core.models import Order, OrderLine, Outcome, Refund, RefundReason, RuleId
from agent.core.policy import rules

D = Decimal
UTC = timezone.utc
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)  # same "today" as the mock-data generator
ALLOW, DENY, ESCALATE = Outcome.ALLOW, Outcome.DENY, Outcome.ESCALATE


# ---- builders -----------------------------------------------------------------------

def make_line(line_no=1, unit_price="50.00", qty=1, final_sale=False, name="Test Mug"):
    return OrderLine(line_no=line_no, sku="SKU-TST-001", name=name, qty=qty,
                     unit_price=D(unit_price), final_sale=final_sale)


def make_order(lines=None, delivered_at=NOW - timedelta(days=5), order_id="O-99999",
               status="delivered"):
    lines = lines or [make_line()]
    subtotal = sum((line.line_total for line in lines), D(0))
    return Order(
        order_id=order_id, customer_id="C-9999", status=status,
        placed_at=NOW - timedelta(days=60), delivered_at=delivered_at,
        lines=lines, subtotal=subtotal, shipping=D("0.00"), total=subtotal,
        payment_last4="4242", payment_method="visa",
    )


_refund_no = iter(range(1000, 10000))


def make_refund(amount, *, order_id="O-99999", line_no=1, customer_id="C-9999",
                status="issued", actor="agent", day=NOW.date()):
    return Refund(
        refund_id=f"RF-{next(_refund_no)}", order_id=order_id, customer_id=customer_id,
        line_no=line_no, amount=D(amount), reason="damaged", status=status, actor=actor,
        created_at=day, idempotency_key=f"{order_id}#{line_no}",
    )


def days_ago(n):
    return NOW.date() - timedelta(days=n)


# ---- BR-1: supervisor approval over $200 ----------------------------------------------

@pytest.mark.parametrize("amount, expected", [
    ("0.01", ALLOW),
    ("64.00", ALLOW),
    ("199.99", ALLOW),
    ("200.00", ALLOW),      # edge: exactly $200.00 is NOT over the limit
    ("200.01", ESCALATE),
    ("649.00", ESCALATE),   # the O-10047 sofa
])
def test_br1_needs_supervisor(amount, expected):
    d = rules.needs_supervisor(D(amount))
    assert (d.rule, d.outcome) == (RuleId.BR1_SUPERVISOR_APPROVAL, expected)


@pytest.mark.parametrize("bad", [D("0"), D("-5.00")])
def test_br1_rejects_non_positive_amounts(bad):
    with pytest.raises(ValueError):
        rules.needs_supervisor(bad)


def test_money_must_be_decimal_not_float():
    with pytest.raises(TypeError):
        rules.needs_supervisor(64.0)


# ---- BR-2: 30-day refund window -------------------------------------------------------

DELIVERED = datetime(2026, 11, 1, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize("now, expected", [
    (DELIVERED + timedelta(hours=1), ALLOW),
    (DELIVERED + timedelta(days=29), ALLOW),
    (DELIVERED + timedelta(days=30), ALLOW),                     # edge: exactly day 30
    (DELIVERED + timedelta(days=30, seconds=1), DENY),           # one second later
    (DELIVERED + timedelta(days=45), DENY),
    # the same instant in another timezone gives the same answer
    ((DELIVERED + timedelta(days=30)).astimezone(timezone(timedelta(hours=-8))), ALLOW),
])
def test_br2_in_refund_window(now, expected):
    d = rules.in_refund_window(make_order(delivered_at=DELIVERED), now)
    assert (d.rule, d.outcome) == (RuleId.BR2_REFUND_WINDOW, expected)


def test_br2_undelivered_order_is_not_in_window():
    d = rules.in_refund_window(make_order(delivered_at=None, status="shipped"), NOW)
    assert d.outcome is DENY
    assert "hasn't been delivered" in d.reason


def test_br2_reason_names_the_deadline():
    d = rules.in_refund_window(make_order(delivered_at=DELIVERED), NOW)
    assert "December 1, 2026" in d.reason


def test_rules_refuse_a_naive_now():
    with pytest.raises(ValueError, match="timezone-aware"):
        rules.in_refund_window(make_order(), datetime(2026, 12, 5, 12, 0))


# ---- BR-3: final sale -----------------------------------------------------------------

@pytest.mark.parametrize("final_sale, reason, expected", [
    (False, RefundReason.CHANGED_MIND, ALLOW),
    (False, RefundReason.DAMAGED, ALLOW),
    (True, RefundReason.DAMAGED, ALLOW),           # the one exception
    (True, RefundReason.CHANGED_MIND, DENY),
    (True, RefundReason.WRONG_ITEM, DENY),
    (True, RefundReason.NOT_AS_DESCRIBED, DENY),
    (True, RefundReason.NOT_RECEIVED, DENY),
    (True, "damaged", ALLOW),                      # plain strings work too
])
def test_br3_final_sale_blocks(final_sale, reason, expected):
    d = rules.final_sale_blocks(make_line(final_sale=final_sale), reason)
    assert (d.rule, d.outcome) == (RuleId.BR3_FINAL_SALE, expected)


# ---- BR-4: frequent refunder ----------------------------------------------------------

@pytest.mark.parametrize("history, expected", [
    ([], ALLOW),
    ([days_ago(10), days_ago(40)], ALLOW),                     # 2 earlier: this is the 3rd, allowed
    ([days_ago(10), days_ago(40), days_ago(80)], ESCALATE),    # 3 earlier: the next goes to a human
    ([days_ago(10), days_ago(40), days_ago(90)], ESCALATE),    # edge: exactly 90 days ago counts
    ([days_ago(10), days_ago(40), days_ago(91)], ALLOW),       # 91 days ago has dropped out
    ([days_ago(0)] * 5, ESCALATE),
])
def test_br4_is_frequent_refunder(history, expected):
    refunds = [make_refund("10.00", day=day) for day in history]
    d = rules.is_frequent_refunder("C-9999", refunds, NOW)
    assert (d.rule, d.outcome) == (RuleId.BR4_FREQUENT_REFUNDER, expected)


def test_br4_ignores_other_customers_and_denied_refunds():
    refunds = [
        make_refund("10.00", customer_id="C-1111", day=days_ago(1)),
        make_refund("10.00", customer_id="C-1111", day=days_ago(2)),
        make_refund("10.00", status="denied", day=days_ago(3)),
        make_refund("10.00", day=days_ago(4)),
    ]
    d = rules.is_frequent_refunder("C-9999", refunds, NOW)
    assert d.outcome is ALLOW
    assert "1 refund(s)" in d.reason


# ---- BR-5: refundable amount ----------------------------------------------------------

TWO_LAMPS = make_order(lines=[make_line(1, "64.00", qty=2), make_line(2, "15.00")])


@pytest.mark.parametrize("earlier, requested, expected, amount", [
    ([], None, ALLOW, "128.00"),                                   # nothing refunded yet
    ([("64.00", "issued")], None, ALLOW, "64.00"),                 # partial: one lamp back
    ([("64.00", "issued"), ("64.00", "issued")], None, DENY, "0.00"),  # fully refunded
    ([("100.00", "pending_approval")], None, ALLOW, "28.00"),      # pending counts: money is reserved
    ([("128.00", "denied")], None, ALLOW, "128.00"),               # denied doesn't count
    ([("64.00", "issued")], "64.00", ALLOW, "64.00"),              # edge: asking for exactly what's left
    ([("64.00", "issued")], "64.01", DENY, "64.00"),               # one cent too much
])
def test_br5_refundable_amount(earlier, requested, expected, amount):
    refunds = [make_refund(a, status=s) for a, s in earlier]
    req = D(requested) if requested else None
    d = rules.refundable_amount(TWO_LAMPS, 1, refunds, requested=req)
    assert (d.rule, d.outcome, d.amount) == (RuleId.BR5_REFUNDABLE_AMOUNT, expected, D(amount))


def test_br5_only_subtracts_refunds_for_this_order_and_line():
    refunds = [
        make_refund("15.00", line_no=2),                 # other line of the same order
        make_refund("64.00", order_id="O-11111"),        # same line number, other order
    ]
    d = rules.refundable_amount(TWO_LAMPS, 1, refunds)
    assert d.amount == D("128.00")


def test_br5_never_goes_negative():
    d = rules.refundable_amount(TWO_LAMPS, 2, [make_refund("15.00", line_no=2), make_refund("15.00", line_no=2)])
    assert (d.outcome, d.amount) == (DENY, D("0.00"))


def test_br5_unknown_line_is_an_error():
    with pytest.raises(ValueError, match="no line 9"):
        rules.refundable_amount(TWO_LAMPS, 9, [])


# ---- BR-7: daily cap on agent refunds -------------------------------------------------

@pytest.mark.parametrize("today, amount, expected", [
    ([], "200.00", ALLOW),
    (["400.00", "400.00"], "200.00", ALLOW),           # edge: lands on exactly $1,000.00
    (["400.00", "400.00"], "200.01", ESCALATE),
    (["999.99"], "0.01", ALLOW),
    (["1000.00"], "0.01", ESCALATE),
])
def test_br7_exceeds_daily_cap(today, amount, expected):
    refunds = [make_refund(a) for a in today]
    d = rules.exceeds_daily_cap(D(amount), refunds, NOW)
    assert (d.rule, d.outcome) == (RuleId.BR7_DAILY_CAP, expected)


def test_br7_only_counts_todays_agent_issued_refunds():
    refunds = [
        make_refund("900.00", actor="supervisor:S-02"),   # supervisor approvals don't count
        make_refund("900.00", day=days_ago(1)),            # yesterday
        make_refund("900.00", status="denied"),            # no money moved
        make_refund("100.00"),                             # counts
    ]
    assert rules.agent_refunds_total(refunds, NOW.date()) == D("100.00")
    assert rules.exceeds_daily_cap(D("900.00"), refunds, NOW).outcome is ALLOW


def test_br7_uses_the_utc_day():
    # 23:30 on Dec 4 in UTC-5 is already Dec 5 in UTC, so a Dec 5 refund counts.
    late_evening = datetime(2026, 12, 4, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    refunds = [make_refund("950.00", day=date(2026, 12, 5))]
    assert rules.exceeds_daily_cap(D("100.00"), refunds, late_evening).outcome is ESCALATE


# ---- the real mock-data scenarios (mock-data/README.md) --------------------------------

@pytest.fixture(scope="module")
def data():
    return load_all()


def test_scenario_o10034_lamp_is_an_instant_refund(data):
    order = data.orders["O-10034"]
    amount = rules.refundable_amount(order, 1, data.refunds)
    assert amount.amount == D("64.00")
    assert rules.in_refund_window(order, NOW).allowed
    assert rules.final_sale_blocks(order.line(1), RefundReason.DAMAGED).allowed
    assert rules.needs_supervisor(amount.amount).allowed


def test_scenario_o10047_sofa_needs_a_supervisor(data):
    amount = rules.refundable_amount(data.orders["O-10047"], 1, data.refunds).amount
    assert rules.needs_supervisor(amount).outcome is ESCALATE


def test_scenario_o10054_is_outside_the_window(data):
    assert rules.in_refund_window(data.orders["O-10054"], NOW).outcome is DENY


def test_scenario_o10055_final_sale_changed_mind_is_denied(data):
    line = data.orders["O-10055"].lines[0]
    assert line.final_sale
    assert rules.final_sale_blocks(line, RefundReason.CHANGED_MIND).outcome is DENY


def test_scenario_c1013_is_a_frequent_refunder(data):
    assert rules.is_frequent_refunder("C-1013", data.refunds, NOW).outcome is ESCALATE
    assert rules.is_frequent_refunder("C-1003", data.refunds, NOW).allowed


def test_scenario_o10015_partial_refund_leaves_one_unit(data):
    # RF-0011 refunded one of the two units on this line.
    line = data.orders["O-10015"].line(1)
    d = rules.refundable_amount(data.orders["O-10015"], 1, data.refunds)
    assert d.amount == line.line_total - D("189.00") == line.unit_price


def test_every_rule_in_terms_json_has_a_function():
    # BR-6 is enforced by identity injection in the tool layer (Step 5), not here.
    covered = {
        rules.needs_supervisor(D("1.00")).rule,
        rules.in_refund_window(make_order(), NOW).rule,
        rules.final_sale_blocks(make_line(), RefundReason.DAMAGED).rule,
        rules.is_frequent_refunder("C-9999", [], NOW).rule,
        rules.refundable_amount(make_order(), 1, []).rule,
        rules.exceeds_daily_cap(D("1.00"), [], NOW).rule,
    }
    assert covered == set(RuleId) - {RuleId.BR6_OWN_ORDERS_ONLY}
