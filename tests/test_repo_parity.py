"""Step 9 "done when": every tool CLI command gives the same answers on REPO=memory and REPO=dynamodb.

One script of CLI commands covers all the repo-backed tools: reads, an eligibility check,
a refund, the same refund again, an escalation (twice), and a supervisor approval. It runs
once per repo, and the printed JSON must match word for word.

Random IDs (token_id, case_id) come from a counter during each run, so both runs see the same
ones. The CLI is pointed at the repo under test by replacing its open_repo().
"""

import itertools
import json

import pytest

from agent import cli
from agent.core.repo import InMemoryRepo
from agent.core.tokens import SECRET_ENV

NOW = ["--now", "2026-12-05T12:00Z"]
SUPERVISOR = ["--actor", "supervisor:S-01"]


def _script():
    """(argv, or a function of the earlier outputs that returns argv)."""
    return [
        ["tool", "lookup_order", "--as", "C-1003"],
        ["tool", "lookup_order", "--as", "C-1003", "--order", "O-10021"],
        ["tool", "lookup_order", "--as", "C-1003", "--order", "O-10005"],  # someone else's
        ["tool", "check_refund_eligibility", "--as", "C-1003", "--order", "O-10034", "--line", "1",
         "--reason", "damaged", *NOW],
        lambda out: ["tool", "issue_refund", "--as", "C-1003", "--order", "O-10034", "--line", "1",
                     "--amount", out[3]["refundable_amount"], "--token", out[3]["confirmation_token"], *NOW],
        lambda out: ["tool", "issue_refund", "--as", "C-1003", "--order", "O-10034", "--line", "1",
                     "--amount", out[3]["refundable_amount"], "--token", out[3]["confirmation_token"], *NOW],
        ["tool", "check_refund_eligibility", "--as", "C-1003", "--order", "O-10034", "--line", "1",
         "--reason", "damaged", *NOW],                                         # nothing left now
        ["tool", "check_refund_eligibility", "--as", "C-1003", "--order", "O-10047", "--line", "1",
         "--reason", "damaged", *NOW],                                         # over $200: escalate
        ["tool", "escalate_to_human", "--as", "C-1003", "--reason", "refund_over_limit",
         "--summary", "Sofa arrived damaged.", "--order", "O-10047", "--amount", "649.00", *NOW],
        ["tool", "escalate_to_human", "--as", "C-1003", "--reason", "refund_over_limit",
         "--summary", "Sofa arrived damaged.", "--order", "O-10047", "--amount", "649.00", *NOW],
        ["tool", "check_refund_eligibility", "--as", "C-1003", *SUPERVISOR, "--order", "O-10047",
         "--line", "1", "--reason", "damaged", *NOW],
        lambda out: ["tool", "issue_refund", "--as", "C-1003", *SUPERVISOR, "--order", "O-10047", "--line", "1",
                     "--amount", out[10]["refundable_amount"], "--token", out[10]["confirmation_token"],
                     "--case", out[8]["case_id"], *NOW],
        ["tool", "lookup_order", "--as", "C-1013"],                            # a frequent refunder
        ["state", "show"],
    ]


def _run_script(open_repo, capsys, monkeypatch) -> list:
    counter = itertools.count(1)
    monkeypatch.setattr("agent.core.tokens.secrets.token_urlsafe", lambda n: f"tok{next(counter):013d}")
    monkeypatch.setattr("agent.core.tools.escalate_to_human.secrets.token_hex", lambda n: f"{next(counter):06X}")
    monkeypatch.setattr(cli, "open_repo", open_repo)
    outputs: list = []
    for step in _script():
        argv = step(outputs) if callable(step) else step
        assert cli.main(argv) == 0, argv
        outputs.append(json.loads(capsys.readouterr().out))
    return outputs


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv(SECRET_ENV, "test-secret-" + "x" * 30)  # test value only


@pytest.mark.parametrize("other", ["moto_repo", pytest.param("dynamodb_local_repo", marks=pytest.mark.integration),
                                   pytest.param("emulator_repo", marks=pytest.mark.integration)])
def test_every_tool_answers_the_same_on_memory_and_dynamodb(other, request, capsys, monkeypatch):
    # Memory: a fresh repo per command, plus the CLI's state file, exactly as on the command line.
    on_memory = _run_script(InMemoryRepo.from_mock_data, capsys, monkeypatch)
    # DynamoDB: the one table set keeps the writes, as DynamoDB Local does between commands.
    dynamo = request.getfixturevalue(other)
    on_dynamo = _run_script(lambda: dynamo, capsys, monkeypatch)

    # The script really did exercise the write paths ...
    assert on_memory[4]["refunded"] is True and on_memory[5]["duplicate"] is True
    assert on_memory[9]["already_open"] is True and on_memory[11]["refunded"] is True
    # ... and DynamoDB gave the same answer at every tool step, money formatting included.
    for i, (a, b) in enumerate(zip(on_memory[:-1], on_dynamo[:-1], strict=True)):
        assert a == b, f"step {i} differs"
    # `state show` lists the same writes. Only the order may differ: memory keeps write order,
    # DynamoDB has none (it sorts refunds by date and refund_id). Audit event_id and session_id
    # are random per command, so they are left out.
    assert _as_set(on_memory[-1]) == _as_set(on_dynamo[-1])


def _as_set(writes: dict) -> dict:
    def rows(items, drop=()):
        return sorted(json.dumps({k: v for k, v in it.items() if k not in drop}, sort_keys=True) for it in items)

    return {"refunds": rows(writes["refunds"]), "cases": rows(writes["cases"]),
            "audit": rows(writes["audit"], drop=("event_id", "session_id"))}
