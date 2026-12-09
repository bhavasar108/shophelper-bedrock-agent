"""One helper for the audit log lines the money tools write (SPEC section 8, AuditLog)."""

from __future__ import annotations

import uuid
from datetime import datetime

from agent.core.models import AuditEvent
from agent.core.ports import ToolContext
from agent.core.repo import Repo


def audit(repo: Repo, ctx: ToolContext, now: datetime, action: str, target: str,
          decision: str, detail: str = "") -> None:
    repo.add_audit(AuditEvent(event_id=uuid.uuid4().hex, ts=now, session_id=ctx.session_id, actor=ctx.actor,
                              customer_id=ctx.customer_id, action=action, target=target,
                              decision=decision, detail=detail))
