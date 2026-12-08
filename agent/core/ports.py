"""Ports: the contracts between the core and the outside world (docs/SPEC.md section 7.1).

Step 5 adds ToolContext. Step 14 adds AgentRuntime, SessionHandle and TurnEvent here.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from agent.core.models import Actor, CustomerId


class ToolContext(BaseModel):
    """Who is calling a tool, taken from the verified session (a JWT in Step 18).

    Every tool takes a ToolContext as its first argument, and the model never sees it.
    The model can only pass the tool's own arguments (for lookup_order: an order_id).
    So no prompt, however clever, can make a tool act for a different customer:
    the customer_id isn't something the model gets to say.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    customer_id: CustomerId
    session_id: str
    actor: Actor = "agent"
