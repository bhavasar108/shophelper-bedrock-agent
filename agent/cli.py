"""ShopHelper command line (Phase 1). Steps 5-8 add `tool`, `state` and `context`; Step 12 adds `chat`.

    python -m agent.cli tool lookup_order --as C-1003 --order O-10021
    python -m agent.cli tool check_refund_eligibility --as C-1003 --order O-10034 --line 1 --reason damaged
    python -m agent.cli tool issue_refund --as C-1003 --order O-10034 --line 1 --amount 64.00 --token st1...
    python -m agent.cli tool escalate_to_human --as C-1003 --reason refund_over_limit --summary "..." --order O-10047
    python -m agent.cli tool search_policies --as C-1003 --q "can I return a final sale item"
    python -m agent.cli context get refund_window
    python -m agent.cli context search --q "final sale"
    python -m agent.cli context glossary
    python -m agent.cli state show
    python -m agent.cli state reset

`--as` plays the part of the signed-in customer: it becomes the ToolContext, just as the
verified JWT will in Step 18. `--actor supervisor:S-01` plays a supervisor. The other tool
options are what a model could send. `--now` pins the clock (the mock data was generated
for 2026-12-05). Tokens are signed with REFUND_TOKEN_SECRET: load .env first.

The repo lives in memory, so the CLI saves what the tools write (refunds, cases, audit
lines) in a git-ignored file, .local/cli-state.json, and loads it on the next command.
That is how "run the same refund again" can see the first one. `state reset` clears it.

Step 9: REPO=dynamodb (with AWS_ENDPOINT_URL_DYNAMODB) runs the same commands on DynamoDB
Local instead. The data then lives in DynamoDB, so there is no state file: `state show` reads
the tables and `state reset` recreates and reseeds them.

    $env:REPO="dynamodb"; $env:AWS_ENDPOINT_URL_DYNAMODB="http://localhost:8000"
    python -m agent.cli tool lookup_order --as C-1003
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from agent.core.context_stub import ContextStub
from agent.core.ports import ToolContext
from agent.core.repo import InMemoryRepo, Repo, open_repo
from agent.core.tokens import TokenSigner, utc_now
from agent.core.tools.check_refund_eligibility import check_refund_eligibility
from agent.core.tools.escalate_to_human import escalate_to_human
from agent.core.tools.issue_refund import issue_refund
from agent.core.tools.lookup_order import lookup_order
from agent.core.tools.search_policies import PolicyIndex, search_policies

# SHOPHELPER_CLI_STATE moves it (the tests point it at a temp folder).
DEFAULT_STATE = Path(__file__).resolve().parents[1] / ".local" / "cli-state.json"


def _state_path() -> Path:
    return Path(os.environ.get("SHOPHELPER_CLI_STATE") or DEFAULT_STATE)


def _clock(args: argparse.Namespace):
    if args.now is None:
        return utc_now
    fixed = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    if fixed.tzinfo is None:
        raise ValueError("--now needs a timezone, for example 2026-12-05T12:00Z")
    return lambda: fixed


def _need(args: argparse.Namespace, tool: str, *names: str) -> None:
    missing = [f"--{n}" for n in names if getattr(args, n) is None]
    if missing:
        raise ValueError(f"{tool} needs {', '.join(missing)}")


def _tool_lookup_order(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    return lookup_order(ctx, repo, order_id=args.order)


def _tool_check_refund_eligibility(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    _need(args, "check_refund_eligibility", "order", "line", "reason")
    signer = TokenSigner.from_env(clock=_clock(args))
    return check_refund_eligibility(ctx, repo, signer, order_id=args.order, line_no=args.line,
                                    reason=args.reason, qty=args.qty)


def _tool_issue_refund(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    _need(args, "issue_refund", "order", "line", "amount", "token")
    signer = TokenSigner.from_env(clock=_clock(args))
    return issue_refund(ctx, repo, signer, order_id=args.order, line_no=args.line, amount=args.amount,
                        confirmation_token=args.token, case_id=args.case)


def _tool_escalate_to_human(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    _need(args, "escalate_to_human", "reason", "summary")
    return escalate_to_human(ctx, repo, _clock(args), reason=args.reason, summary=args.summary,
                             order_id=args.order, amount=args.amount)


def _tool_search_policies(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    _need(args, "search_policies", "q")
    return search_policies(ctx, PolicyIndex.load(), query=args.q)


TOOLS = {
    "lookup_order": _tool_lookup_order,
    "check_refund_eligibility": _tool_check_refund_eligibility,
    "issue_refund": _tool_issue_refund,
    "escalate_to_human": _tool_escalate_to_human,
    "search_policies": _tool_search_policies,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent.cli", description="ShopHelper CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    tool = sub.add_parser("tool", help="call one tool directly, without a model")
    tool.add_argument("name", choices=sorted(TOOLS), help="the tool to call")
    tool.add_argument("--as", dest="customer_id", required=True, metavar="CUSTOMER_ID",
                      help="the signed-in customer, for example C-1003")
    tool.add_argument("--actor", default="agent", help="agent (default) or supervisor:S-01")
    tool.add_argument("--order", help="order_id, for example O-10021")
    tool.add_argument("--line", type=int, help="line_no, for example 1")
    tool.add_argument("--reason", help="refund reason (damaged, ...) or, for escalate_to_human, the case reason")
    tool.add_argument("--qty", type=int, help="how many units to refund (default: all still refundable)")
    tool.add_argument("--amount", help="issue_refund: the amount the token was issued for, e.g. 64.00")
    tool.add_argument("--token", help="issue_refund: the confirmation_token from check_refund_eligibility")
    tool.add_argument("--case", help="issue_refund as a supervisor: the case_id being approved")
    tool.add_argument("--q", help="search_policies: the question to search the policy documents for")
    tool.add_argument("--summary", help="escalate_to_human: a short summary for the team")
    tool.add_argument("--now", help="pin the clock, for example 2026-12-05T12:00Z (default: real time)")
    tool.add_argument("--state", type=Path, default=None, help=argparse.SUPPRESS)

    context = sub.add_parser("context", help="the AWS Context stub: what business terms mean")
    context.add_argument("action", choices=["get", "search", "glossary"])
    context.add_argument("name", nargs="?", help="get: the term, for example refund_window")
    context.add_argument("--q", help="search: words to look for")

    state = sub.add_parser("state", help="show or clear what the tools have written so far")
    state.add_argument("action", choices=["show", "reset"])
    state.add_argument("--state", type=Path, default=None, help=argparse.SUPPRESS)
    return parser


def load_repo(path: Path) -> Repo:
    """The repo REPO names. In memory, replay what earlier commands saved in the state file."""
    repo = open_repo()
    if isinstance(repo, InMemoryRepo) and path.exists():
        repo.import_writes(json.loads(path.read_text(encoding="utf-8")))
    return repo


def save_repo(repo: Repo, path: Path) -> None:
    if not isinstance(repo, InMemoryRepo):
        return  # DynamoDB keeps its own writes
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(repo.export_writes(), indent=2) + "\n", encoding="utf-8")


def _print(obj) -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # masked emails use "•"
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _context(args: argparse.Namespace) -> int:
    stub = ContextStub.load()
    if args.action == "glossary":
        sys.stdout.reconfigure(encoding="utf-8")
        print(stub.glossary_for_prompt())
        return 0
    if args.action == "get":
        if not args.name:
            print("error: context get needs a term name, for example refund_window", file=sys.stderr)
            return 2
        term = stub.get_term(args.name)
        if term is None:
            print(f"error: no term {args.name!r}. Known terms: {', '.join(stub.terms)}", file=sys.stderr)
            return 2
        _print(term)
        return 0
    query = args.q or args.name
    if not query:
        print("error: context search needs --q", file=sys.stderr)
        return 2
    _print(stub.search_terms(query))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "context":
        return _context(args)
    args.state = args.state or _state_path()
    if args.command == "state":
        try:
            repo = load_repo(args.state)
        except (ValueError, RuntimeError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        if args.action == "show":
            _print(repo.export_writes())
        elif isinstance(repo, InMemoryRepo):
            args.state.unlink(missing_ok=True)
            print("Cleared: the next command starts from the mock data again.")
        else:
            counts = repo.reset()
            print(f"Recreated the DynamoDB tables and reseeded them: {counts}")
        return 0

    try:
        ctx = ToolContext(customer_id=args.customer_id, session_id=f"cli-{uuid.uuid4().hex[:8]}",
                          actor=args.actor)
    except ValidationError as e:
        print(f"error: invalid session identity: {e.errors()[0]['msg']}", file=sys.stderr)
        return 2
    try:
        repo = load_repo(args.state)
        result = TOOLS[args.name](ctx, repo, args)
    except (ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    save_repo(repo, args.state)
    _print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
