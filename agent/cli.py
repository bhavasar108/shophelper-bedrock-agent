"""ShopHelper command line (Phase 1). Step 5 adds `tool`; later steps add `context`, `chat` and `token`.

    python -m agent.cli tool lookup_order --as C-1003
    python -m agent.cli tool lookup_order --as C-1003 --order O-10021

`--as` plays the part of the signed-in customer: it becomes the ToolContext, just as the
verified JWT will in Step 18. The tool arguments (--order) are what a model could send.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

from pydantic import ValidationError

from agent.core.ports import ToolContext
from agent.core.repo import InMemoryRepo
from agent.core.tools.lookup_order import lookup_order


def _tool_lookup_order(ctx: ToolContext, repo, args: argparse.Namespace) -> dict:
    return lookup_order(ctx, repo, order_id=args.order)


TOOLS = {"lookup_order": _tool_lookup_order}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent.cli", description="ShopHelper CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    tool = sub.add_parser("tool", help="call one tool directly, without a model")
    tool.add_argument("name", choices=sorted(TOOLS), help="the tool to call")
    tool.add_argument("--as", dest="customer_id", required=True, metavar="CUSTOMER_ID",
                      help="the signed-in customer, for example C-1003")
    tool.add_argument("--actor", default="agent", help="agent (default) or supervisor:S-01")
    tool.add_argument("--order", help="order_id argument, for example O-10021")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        ctx = ToolContext(customer_id=args.customer_id, session_id=f"cli-{uuid.uuid4().hex[:8]}",
                          actor=args.actor)
    except ValidationError as e:
        print(f"error: invalid session identity: {e.errors()[0]['msg']}", file=sys.stderr)
        return 2
    result = TOOLS[args.name](ctx, InMemoryRepo.from_mock_data(), args)
    sys.stdout.reconfigure(encoding="utf-8")  # masked emails use "•"
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
