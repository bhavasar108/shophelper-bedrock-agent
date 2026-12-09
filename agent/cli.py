"""ShopHelper command line (Phase 1). Steps 5-6 add `tool`; later steps add `context`, `chat` and `token`.

    python -m agent.cli tool lookup_order --as C-1003
    python -m agent.cli tool lookup_order --as C-1003 --order O-10021
    python -m agent.cli tool check_refund_eligibility --as C-1003 --order O-10034 --line 1 --reason damaged

`--as` plays the part of the signed-in customer: it becomes the ToolContext, just as the
verified JWT will in Step 18. The tool arguments (--order, --line, --reason, --qty) are
what a model could send. `--now` pins the clock (the mock data was generated for 2026-12-05).
check_refund_eligibility signs tokens with REFUND_TOKEN_SECRET: load .env first.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime

from pydantic import ValidationError

from agent.core.ports import ToolContext
from agent.core.repo import InMemoryRepo
from agent.core.tokens import TokenSigner, utc_now
from agent.core.tools.check_refund_eligibility import check_refund_eligibility
from agent.core.tools.lookup_order import lookup_order


def _clock(args: argparse.Namespace):
    if args.now is None:
        return utc_now
    fixed = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    if fixed.tzinfo is None:
        raise ValueError("--now needs a timezone, for example 2026-12-05T12:00Z")
    return lambda: fixed


def _tool_lookup_order(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    return lookup_order(ctx, repo, order_id=args.order)


def _tool_check_refund_eligibility(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    if args.order is None or args.line is None or args.reason is None:
        raise ValueError("check_refund_eligibility needs --order, --line and --reason")
    signer = TokenSigner.from_env(clock=_clock(args))
    return check_refund_eligibility(ctx, repo, signer, order_id=args.order, line_no=args.line,
                                    reason=args.reason, qty=args.qty)


TOOLS = {
    "lookup_order": _tool_lookup_order,
    "check_refund_eligibility": _tool_check_refund_eligibility,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent.cli", description="ShopHelper CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    tool = sub.add_parser("tool", help="call one tool directly, without a model")
    tool.add_argument("name", choices=sorted(TOOLS), help="the tool to call")
    tool.add_argument("--as", dest="customer_id", required=True, metavar="CUSTOMER_ID",
                      help="the signed-in customer, for example C-1003")
    tool.add_argument("--actor", default="agent", help="agent (default) or supervisor:S-01")
    tool.add_argument("--order", help="order_id argument, for example O-10021")
    tool.add_argument("--line", type=int, help="line_no argument, for example 1")
    tool.add_argument("--reason", help="damaged, wrong_item, not_as_described, changed_mind or not_received")
    tool.add_argument("--qty", type=int, help="how many units to refund (default: all still refundable)")
    tool.add_argument("--now", help="pin the clock, for example 2026-12-05T12:00Z (default: real time)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        ctx = ToolContext(customer_id=args.customer_id, session_id=f"cli-{uuid.uuid4().hex[:8]}",
                          actor=args.actor)
    except ValidationError as e:
        print(f"error: invalid session identity: {e.errors()[0]['msg']}", file=sys.stderr)
        return 2
    try:
        result = TOOLS[args.name](ctx, InMemoryRepo.from_mock_data(), args)
    except (ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    sys.stdout.reconfigure(encoding="utf-8")  # masked emails use "•"
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
