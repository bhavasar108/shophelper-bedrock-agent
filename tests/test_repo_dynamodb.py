"""Step 9: what is special about DynamoRepo. The shared contract is in test_repo.py; these
tests cover storage details: the item format, the helper items, retries and the endpoint guard."""

import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from botocore.credentials import SharedCredentialProvider
from botocore.exceptions import ClientError

from agent import cli
from agent.core.models import AuditEvent, Case, CaseStatus, Refund, RefundStatus
from agent.core.policy.rules import agent_refunds_total
from agent.core.repo import ConflictError, InMemoryRepo, RepoError, open_repo
from agent.core.repo_dynamodb import DynamoRepo, _reasons, from_item, to_item

ROOT = Path(__file__).resolve().parents[1]
AT = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def refund(refund_id="RF-9001", amount="64.00", key="tok-9001"):
    return Refund(refund_id=refund_id, order_id="O-10034", customer_id="C-1003", line_no=1, amount=Decimal(amount),
                  reason="damaged", status="issued", actor="agent", created_at=AT.date(), idempotency_key=key)


# ---- the item format --------------------------------------------------------------------

def test_money_is_a_dynamodb_number_and_keeps_its_cents():
    item = to_item(refund(amount="64.00"))
    assert item["amount"] == {"N": "64.00"} and item["created_at"] == {"S": "2026-12-05"}
    assert item["line_no"] == {"N": "1"} and "case_id" not in item  # None is left out, not stored as NULL
    # DynamoDB hands numbers back without trailing zeros; money fields get their cents back.
    item["amount"] = {"N": "64"}
    back = from_item(Refund, item)
    assert str(back.amount) == "64.00" and back.line_no == 1 and isinstance(back.line_no, int)


def test_every_seeded_record_reads_back_unchanged(moto_repo, mock_data):
    for order in mock_data.orders.values():
        assert moto_repo.get_order(order.customer_id, order.order_id) == order
    for product in mock_data.products.values():
        assert moto_repo.get_product(product.sku) == product
    by_customer = defaultdict(list)
    for r in mock_data.refunds:
        by_customer[r.customer_id].append(r)
    for customer_id, refunds in by_customer.items():
        assert moto_repo.list_customer_refunds(customer_id) == sorted(refunds, key=lambda r: (r.created_at, r.refund_id))


def test_seeding_starts_the_daily_counters_at_what_the_mock_data_says(moto_repo, mock_data):
    for day in {r.created_at for r in mock_data.refunds}:
        assert moto_repo.refunds_today_total(day) == agent_refunds_total(mock_data.refunds, day)


def test_helper_items_never_show_up_as_refunds(moto_repo):
    # O-10015 line 1 has a LINE#1 counter in the same partition as its refund RF-0011.
    assert [r.refund_id for r in moto_repo.list_refunds("O-10015")] == ["RF-0011"]
    moto_repo.add_refund(refund())
    assert [r.refund_id for r in moto_repo.list_refunds("O-10034")] == ["RF-9001"]
    assert [r.refund_id for r in moto_repo.list_customer_refunds("C-1003")] == ["RF-0005", "RF-9001"]


def test_audit_items_carry_their_keys_but_events_come_back_clean(moto_repo):
    event = AuditEvent(event_id="e1", ts=AT, session_id="s", actor="agent", customer_id="C-1003",
                       action="issue_refund", target="O-10034#1", decision="allow")
    moto_repo.add_audit(event)
    assert moto_repo.list_audit() == [event]
    assert to_item(event, day="2026-12-05")["day"] == {"S": "2026-12-05"}


# ---- transactions and conflicts ---------------------------------------------------------

class _Flaky:
    """Cancels the first `n` transactions as if another writer touched the same items."""

    def __init__(self, client, n, how="reason"):
        self._client, self.left, self.calls, self._how = client, n, 0, how

    def __getattr__(self, name):
        return getattr(self._client, name)

    def transact_write_items(self, **kwargs):
        self.calls += 1
        if self.left:
            self.left -= 1
            if self._how == "reason":
                raise ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
                                   "CancellationReasons": [{"Code": "TransactionConflict"}]}, "TransactWriteItems")
            raise ClientError({"Error": {"Code": "TransactionConflictException", "Message": "busy"}},
                              "TransactWriteItems")
        return self._client.transact_write_items(**kwargs)


@pytest.mark.parametrize("how", ["reason", "exception"])
def test_a_transaction_conflict_is_retried(moto_repo, how):
    flaky = _Flaky(moto_repo._c, 2, how)
    repo = DynamoRepo(flaky, moto_repo._prefix)
    assert repo.add_refund(refund()) == refund()
    assert flaky.calls == 3


def test_too_many_conflicts_give_up_with_a_repo_error(moto_repo, monkeypatch):
    monkeypatch.setattr("agent.core.repo_dynamodb.time.sleep", lambda s: None)  # skip the back-off
    repo = DynamoRepo(_Flaky(moto_repo._c, 99), moto_repo._prefix)
    with pytest.raises(RepoError, match="try again"):
        repo.add_refund(refund())
    assert repo.list_refunds("O-10034") == []  # all or nothing: no counter moved either
    assert repo.refunds_today_total(AT.date()) == moto_repo.refunds_today_total(AT.date())


def test_other_cancellations_are_not_retried(moto_repo):
    class Throttled(_Flaky):
        def transact_write_items(self, **kwargs):
            self.calls += 1
            raise ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "x"},
                               "CancellationReasons": [{"Code": "ThrottlingError"}]}, "TransactWriteItems")

    client = Throttled(moto_repo._c, 0)
    with pytest.raises(RepoError, match="ThrottlingError"):
        DynamoRepo(client, moto_repo._prefix).add_refund(refund())
    assert client.calls == 1


def test_cancellation_reasons_can_come_from_the_message():
    e = ClientError({"Error": {"Code": "TransactionCanceledException",
                               "Message": "Transaction cancelled, please refer cancellation reasons for specific "
                                          "reasons [None, ConditionalCheckFailed]"}}, "TransactWriteItems")
    assert _reasons(e) == ["None", "ConditionalCheckFailed"]


def test_a_failed_write_moves_no_counter(moto_repo):
    moto_repo.add_refund(refund())
    before = moto_repo.refunds_today_total(AT.date())
    with pytest.raises(ConflictError):
        moto_repo.add_refund(refund(refund_id="RF-9002"))  # same idempotency key
    assert moto_repo.refunds_today_total(AT.date()) == before


def test_a_case_decided_between_read_and_write_is_not_overwritten(moto_repo, monkeypatch):
    open_case = Case(case_id="CASE-9001", customer_id="C-1003", order_id="O-10047", reason="refund_over_limit",
                     summary="Sofa.", created_at=AT)
    moto_repo.add_case(open_case)
    moto_repo.decide_case("CASE-9001", status=CaseStatus.APPROVED, by="supervisor:S-01", at=AT)
    # A second supervisor read the case while it was still open ...
    monkeypatch.setattr(moto_repo, "get_case", lambda case_id: open_case)
    # ... so only the condition on the write can stop the second decision.
    with pytest.raises(ConflictError, match="someone else"):
        moto_repo.decide_case("CASE-9001", status=CaseStatus.DENIED, by="supervisor:S-02", at=AT)
    monkeypatch.undo()
    assert moto_repo.get_case("CASE-9001").status is CaseStatus.APPROVED


def test_a_denied_refund_takes_no_idempotency_key_and_no_money(moto_repo):
    denied = refund().model_copy(update={"status": RefundStatus.DENIED})
    moto_repo.add_refund(denied)
    moto_repo.add_refund(refund(refund_id="RF-9002"))  # same key, now live: allowed
    assert len(moto_repo.list_refunds("O-10034")) == 2


# ---- choosing and reaching the repo -----------------------------------------------------

def test_open_repo_defaults_to_memory(monkeypatch):
    assert isinstance(open_repo(), InMemoryRepo)
    with pytest.raises(ValueError, match="memory, dynamodb"):
        open_repo("postgres")


def test_dynamodb_needs_an_explicit_endpoint(_fake_aws_env):
    with pytest.raises(RuntimeError, match="AWS_ENDPOINT_URL_DYNAMODB"):
        open_repo("dynamodb")


def test_from_env_uses_the_endpoint_and_dummy_credentials(_fake_aws_env, monkeypatch):
    monkeypatch.setenv("AWS_ENDPOINT_URL_DYNAMODB", "http://localhost:8000")
    monkeypatch.setenv("TABLE_PREFIX", "shophelper-x")
    repo = DynamoRepo.from_env()
    assert repo._c.meta.endpoint_url == "http://localhost:8000"
    assert repo._c._request_signer._credentials.access_key == "local"
    assert repo._t("orders") == "shophelper-x-orders"


def _fake_emulator_run(home, port=9297):
    run = home / str(port)
    run.mkdir(parents=True)
    # The emulator writes a standard credentials file. Test values only.
    p = SharedCredentialProvider
    (run / "emulator_credentials").write_text(f"[default]\n{p.ACCESS_KEY} = EMUKEY\n{p.SECRET_KEY} = EMUSECRET\n")
    (run / "ca.pem").write_text("not a real CA\n")
    return run


def test_an_https_endpoint_uses_the_emulators_own_keys_and_ca(_fake_aws_env, monkeypatch, tmp_path):
    # Step 10: the AWS Emulator checks signatures, and makes new keys and a new CA on every start.
    run = _fake_emulator_run(tmp_path)
    monkeypatch.setenv("AWS_EMULATOR_HOME", str(tmp_path))
    monkeypatch.setenv("AWS_ENDPOINT_URL_DYNAMODB", "https://127.0.0.1:9297")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "from-the-shell")  # never used
    repo = DynamoRepo.from_env()
    assert repo._c.meta.endpoint_url == "https://127.0.0.1:9297"
    assert repo._c._request_signer._credentials.access_key == "EMUKEY"
    assert repo._c._endpoint.http_session._verify == str(run / "ca.pem")


def test_the_emulator_port_picks_the_run(_fake_aws_env, monkeypatch, tmp_path):
    # Each running copy has its own port, keys and CA. A port with no run is an error.
    _fake_emulator_run(tmp_path, port=9297)
    monkeypatch.setenv("AWS_EMULATOR_HOME", str(tmp_path))
    monkeypatch.setenv("AWS_ENDPOINT_URL_DYNAMODB", "https://127.0.0.1:9300")
    with pytest.raises(RuntimeError, match="port 9300"):
        DynamoRepo.from_env()


def test_cli_reports_a_missing_endpoint(_fake_aws_env, monkeypatch, capsys):
    monkeypatch.setenv("REPO", "dynamodb")
    assert cli.main(["tool", "lookup_order", "--as", "C-1003"]) == 2
    assert "AWS_ENDPOINT_URL_DYNAMODB" in capsys.readouterr().err
    assert cli.main(["state", "show"]) == 2


def test_cli_state_reset_reseeds_dynamodb(moto_repo, monkeypatch, capsys):
    monkeypatch.setattr(cli, "open_repo", lambda: moto_repo)
    moto_repo.add_refund(refund())
    assert cli.main(["state", "reset"]) == 0
    assert "reseeded" in capsys.readouterr().out
    assert moto_repo.list_refunds("O-10034") == []
    assert cli.main(["state", "show"]) == 0


def test_the_seed_script_refuses_without_an_endpoint(_fake_aws_env):
    run = subprocess.run([sys.executable, str(ROOT / "local" / "seed" / "seed.py")], capture_output=True, text=True,
                         cwd=ROOT)
    assert run.returncode != 0 and "refusing" in run.stderr
