"""Steps 4 and 9: the Repo interface, InMemoryRepo and DynamoRepo.

The tests only use the `Repo` protocol, through the `repo` fixture. Since Step 9 that fixture
is parametrized, so every test here runs against each implementation:

    memory          InMemoryRepo
    moto            DynamoRepo on moto's in-process fake (no Docker)
    dynamodb-local  DynamoRepo on a real DynamoDB Local server (marked integration;
                    skipped when it isn't running)
    emulator        DynamoRepo on the AWS Emulator (Step 10; integration, skipped likewise)

One set of tests is the contract. The AWS Emulator, added in Step 10, only had to pass it.
"""

import threading
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from agent.core.models import AuditEvent, Case, CaseStatus
from agent.core.models import Refund
from agent.core.repo import ConflictError, DailyCapError, InMemoryRepo, OverRefundError, Repo, RepoError

D = Decimal
TODAY = date(2026, 12, 5)  # the mock-data generator's "today"


@pytest.fixture(params=["memory", "moto", pytest.param("dynamodb-local", marks=pytest.mark.integration),
                        pytest.param("emulator", marks=pytest.mark.integration)])
def repo(request) -> Repo:
    # A fresh repo per test, so one test's writes never leak into another.
    if request.param == "memory":
        return InMemoryRepo.from_mock_data()
    return request.getfixturevalue(f"{request.param.replace('-', '_')}_repo")


def refund(refund_id="RF-9001", order_id="O-10034", customer_id="C-1003", line_no=1,
           amount="64.00", status="issued", actor="agent", day=TODAY):
    return Refund(refund_id=refund_id, order_id=order_id, customer_id=customer_id,
                  line_no=line_no, amount=D(amount), reason="damaged", status=status,
                  actor=actor, created_at=day, idempotency_key=f"{order_id}#{line_no}")


def case(case_id="CASE-9001", customer_id="C-1003", order_id="O-10047"):
    return Case(case_id=case_id, customer_id=customer_id, order_id=order_id,
                reason="refund_over_limit", amount=D("649.00"), summary="Sofa, wrong colour.",
                created_at=datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc))


def test_repo_satisfies_the_protocol(repo):
    assert isinstance(repo, Repo)


# ---- reads --------------------------------------------------------------------------

def test_get_order_returns_the_customers_own_order(repo):
    order = repo.get_order("C-1003", "O-10034")
    assert order is not None and order.order_id == "O-10034"


@pytest.mark.parametrize("customer_id, order_id", [
    ("C-1003", "O-10005"),   # exists, but belongs to C-1001 (pinned cross-account scenario)
    ("C-1003", "O-99999"),   # doesn't exist
    ("C-9999", "O-10034"),   # unknown customer
])
def test_get_order_hides_other_customers_orders(repo, customer_id, order_id):
    # Same answer for "someone else's" and "doesn't exist": nothing leaks.
    assert repo.get_order(customer_id, order_id) is None


def test_list_orders_is_newest_first_and_only_the_customers(repo):
    orders = repo.list_orders("C-1003")
    ids = {o.order_id for o in orders}
    assert {"O-10021", "O-10034", "O-10047"} <= ids
    assert all(o.customer_id == "C-1003" for o in orders)
    assert [o.placed_at for o in orders] == sorted((o.placed_at for o in orders), reverse=True)


def test_list_orders_for_unknown_customer_is_empty(repo):
    assert repo.list_orders("C-9999") == []


def test_get_product(repo):
    order = repo.get_order("C-1003", "O-10034")
    product = repo.get_product(order.lines[0].sku)
    assert product is not None and product.sku == order.lines[0].sku
    assert repo.get_product("SKU-XXX-999") is None


def test_list_refunds_by_order_and_by_customer(repo):
    assert [r.refund_id for r in repo.list_refunds("O-10015")] == ["RF-0011"]
    assert repo.list_refunds("O-10034") == []
    c1013 = repo.list_customer_refunds("C-1013")
    assert len(c1013) == 3 and all(r.customer_id == "C-1013" for r in c1013)


# ---- add_refund ---------------------------------------------------------------------

def test_add_refund_then_read_it_back(repo):
    new = refund()
    assert repo.add_refund(new) == new
    assert repo.list_refunds("O-10034") == [new]
    assert new in repo.list_customer_refunds("C-1003")


def test_writes_dont_leak_between_repos():
    a, b = InMemoryRepo.from_mock_data(), InMemoryRepo.from_mock_data()
    a.add_refund(refund())
    assert b.list_refunds("O-10034") == []


@pytest.mark.parametrize("second", [
    refund(refund_id="RF-9002"),                              # same line, issued again
    refund(refund_id="RF-9002", status="pending_approval"),   # same line, waiting for approval
    refund(refund_id="RF-9001", line_no=1, amount="1.00"),    # reused refund_id
])
def test_add_refund_rejects_duplicates(repo, second):
    repo.add_refund(refund())
    with pytest.raises(ConflictError):
        repo.add_refund(second)
    assert len(repo.list_refunds("O-10034")) == 1


def test_a_denied_refund_doesnt_block_a_new_request(repo):
    # O-10054 line 1 has a denied refund (RF-0010) in the mock data.
    repo.add_refund(refund(refund_id="RF-9003", order_id="O-10054", customer_id="C-1010",
                           amount="10.00", status="pending_approval"))
    assert len(repo.list_refunds("O-10054")) == 2


def test_the_remaining_unit_after_a_partial_refund_can_be_refunded(repo):
    # RF-0011 already refunded one unit of O-10015 line 1 (2 x $189.00). Since Step 7 the
    # idempotency key is per request (the token_id), so the second unit can be refunded ...
    repo.add_refund(refund(refund_id="RF-9004", order_id="O-10015", customer_id="C-1017", amount="189.00"))
    # ... but not a cent more: BR-5 is checked again at write time.
    with pytest.raises(OverRefundError):
        repo.add_refund(Refund(**{**refund(refund_id="RF-9005", order_id="O-10015", customer_id="C-1017",
                                           amount="0.01").model_dump(), "idempotency_key": "another-key"}))


def test_over_refund_is_refused_at_write_time(repo):
    with pytest.raises(OverRefundError):
        repo.add_refund(refund(amount="64.01"))  # the lamp line is $64.00
    assert repo.list_refunds("O-10034") == []


def test_a_denied_refund_doesnt_use_up_the_line(repo):
    repo.add_refund(refund(refund_id="RF-9006", amount="64.00", status="denied"))
    repo.add_refund(Refund(**{**refund(refund_id="RF-9007").model_dump(), "idempotency_key": "key-9007"}))
    assert len(repo.list_refunds("O-10034")) == 2


def test_the_daily_cap_is_checked_at_write_time(repo):
    cap = D("100.00")
    repo.add_refund(refund(amount="64.00"), agent_daily_cap=cap)
    with pytest.raises(DailyCapError):
        repo.add_refund(refund(refund_id="RF-9008", order_id="O-10021", amount="38.00", line_no=2),
                        agent_daily_cap=cap)
    # A supervisor's refund doesn't count toward the agent's cap.
    repo.add_refund(refund(refund_id="RF-9009", order_id="O-10021", amount="38.00", line_no=2,
                           actor="supervisor:S-01"), agent_daily_cap=cap)


def test_a_duplicate_carries_the_existing_refund(repo):
    first = repo.add_refund(refund())
    with pytest.raises(ConflictError) as e:
        repo.add_refund(refund(refund_id="RF-9002"))
    assert e.value.existing == first


# ---- cases and audit (Step 7) ---------------------------------------------------------

def test_decide_case_only_once(repo):
    repo.add_case(case())
    at = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)
    decided = repo.decide_case("CASE-9001", status=CaseStatus.APPROVED, by="supervisor:S-01", at=at,
                               reason="ok", refund_id="RF-9001")
    assert decided.status is CaseStatus.APPROVED and decided.refund_id == "RF-9001"
    assert repo.get_case("CASE-9001") == decided
    with pytest.raises(ConflictError):
        repo.decide_case("CASE-9001", status=CaseStatus.DENIED, by="supervisor:S-01", at=at)
    with pytest.raises(RepoError):
        repo.decide_case("CASE-0000", status=CaseStatus.DENIED, by="supervisor:S-01", at=at)
    with pytest.raises(ValueError):
        repo.decide_case("CASE-9001", status=CaseStatus.OPEN, by="supervisor:S-01", at=at)


def test_writes_survive_export_and_import(repo):
    repo.add_refund(refund())
    repo.add_case(case())
    repo.add_audit(AuditEvent(event_id="e1", ts=datetime(2026, 12, 5, tzinfo=timezone.utc), session_id="s",
                              actor="agent", customer_id="C-1003", action="issue_refund", target="O-10034#1",
                              decision="allow"))
    again = InMemoryRepo.from_mock_data()
    again.import_writes(repo.export_writes())
    assert again.export_writes() == repo.export_writes()
    assert [r.refund_id for r in again.list_refunds("O-10034")] == ["RF-9001"]
    assert again.list_cases("C-1003")[0].case_id == "CASE-9001"


@pytest.mark.parametrize("bad", [
    refund(order_id="O-10005"),       # C-1003 doesn't own O-10005
    refund(order_id="O-99999"),       # no such order
    refund(line_no=9),                # no such line
])
def test_add_refund_rejects_refunds_that_dont_match_an_order(repo, bad):
    with pytest.raises(RepoError):
        repo.add_refund(bad)


def test_concurrent_duplicate_refunds_only_one_wins(repo):
    # 20 threads race to refund the same line. The check-and-write is atomic,
    # so exactly one succeeds: the in-memory stand-in for a DynamoDB conditional put.
    wins, conflicts = [], []
    start = threading.Barrier(20)

    def attempt(i):
        start.wait()
        try:
            wins.append(repo.add_refund(refund(refund_id=f"RF-{9100 + i}")))
        except ConflictError:
            conflicts.append(i)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert (len(wins), len(conflicts)) == (1, 19)


# ---- refunds_today_total (BR-7) ------------------------------------------------------

def test_refunds_today_total_adds_up(repo):
    before = repo.refunds_today_total(TODAY)
    repo.add_refund(refund(refund_id="RF-9201", order_id="O-10034", amount="64.00"))
    repo.add_refund(refund(refund_id="RF-9202", order_id="O-10021", amount="12.50"))
    assert repo.refunds_today_total(TODAY) == before + D("76.50")


def test_refunds_today_total_counts_only_agent_issued_today(repo):
    before = repo.refunds_today_total(TODAY)
    repo.add_refund(refund(refund_id="RF-9301", order_id="O-10047", amount="649.00",
                           actor="supervisor:S-01"))                     # supervisor
    repo.add_refund(refund(refund_id="RF-9302", order_id="O-10034", amount="64.00",
                           day=date(2026, 12, 4)))                       # yesterday
    assert repo.refunds_today_total(TODAY) == before


def test_refunds_today_total_on_a_quiet_day_is_zero(repo):
    assert repo.refunds_today_total(date(2020, 1, 1)) == D("0.00")


# ---- add_case -----------------------------------------------------------------------

def test_add_case_and_reject_a_duplicate(repo):
    assert repo.add_case(case()).case_id == "CASE-9001"
    with pytest.raises(ConflictError):
        repo.add_case(case())


@pytest.mark.parametrize("bad", [
    case(customer_id="C-9999"),                 # unknown customer
    case(order_id="O-10005"),                   # someone else's order
])
def test_add_case_rejects_cases_that_dont_match(repo, bad):
    with pytest.raises(RepoError):
        repo.add_case(bad)
