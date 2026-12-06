"""Stub Lambda handlers. Phase 1 replaces these with agent/core/tools.

chat_handler: placeholder for the chat API until AgentCore Runtime is wired
(Phase 2 calls InvokeAgentRuntime here, or API Gateway integrates directly).
tools_handler: entrypoint for AgentCore Gateway Lambda targets.
"""
import json
import os


def chat_handler(event, context):
    return {
        "statusCode": 200,
        "headers": {"content-type": "application/json"},
        "body": json.dumps({"message": "ShopHelper scaffold: agent not deployed yet", "runtime": os.environ.get("SHOPHELPER_RUNTIME", "none")}),
    }


def tools_handler(event, context):
    tool = (event or {}).get("tool", "unknown")
    return {"error": "not_implemented", "tool": tool}
