"""Terminal escalation node."""

from __future__ import annotations

from typing import Any

from app.agents.common import AgentServices
from app.orchestrator.state import IncidentState, TraceEvent


class EscalationAgent:
    def __init__(self, services: AgentServices) -> None:
        self._services = services

    async def __call__(self, state: IncidentState) -> dict[str, Any]:
        reason = (
            state.get("failure_reason")
            or state.get("last_stderr")
            or ("Remediation could not be completed safely")
        )
        event: TraceEvent = await self._services.emit(
            state,
            node="escalate",
            event_type="node_end",
            message=f"Escalated for human review: {reason}",
            attempt=int(state.get("attempt_count", 0)),
        )
        return {
            "status": "escalated",
            "failure_reason": reason,
            "trace_events": [event],
        }
