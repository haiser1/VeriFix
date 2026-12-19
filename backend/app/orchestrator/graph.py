"""LangGraph wiring for the bounded cyclic remediation workflow."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from langgraph.graph import END, START, StateGraph

from app.agents.common import AgentServices
from app.agents.escalation import EscalationAgent
from app.agents.patcher import PatcherAgent
from app.agents.pull_request import PullRequestAgent
from app.agents.reproducer import ReproducerAgent
from app.agents.triage import TriageAgent
from app.agents.verifier import VerifierAgent
from app.orchestrator.state import IncidentState

Node = Callable[[IncidentState], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class AgentNodes:
    triage: Node
    reproduce: Node
    patch: Node
    verify: Node
    open_pr: Node
    escalate: Node


def build_default_nodes(services: AgentServices) -> AgentNodes:
    return AgentNodes(
        triage=TriageAgent(services),
        reproduce=ReproducerAgent(services),
        patch=PatcherAgent(services),
        verify=VerifierAgent(services),
        open_pr=PullRequestAgent(services),
        escalate=EscalationAgent(services),
    )


def build_graph(
    services: AgentServices,
    *,
    checkpointer: Any,
    nodes: AgentNodes | None = None,
) -> Any:
    graph_nodes = nodes or build_default_nodes(services)
    builder = StateGraph(IncidentState)
    builder.add_node("triage", cast(Any, graph_nodes.triage))
    builder.add_node("reproduce", cast(Any, graph_nodes.reproduce))
    builder.add_node("patch", cast(Any, graph_nodes.patch))
    builder.add_node("verify", cast(Any, graph_nodes.verify))
    builder.add_node("open_pr", cast(Any, graph_nodes.open_pr))
    builder.add_node("escalate", cast(Any, graph_nodes.escalate))

    builder.add_conditional_edges(
        START,
        route_start,
        {
            "triage": "triage",
            "reproduce": "reproduce",
            "patch": "patch",
            "verify": "verify",
            "open_pr": "open_pr",
        },
    )
    builder.add_conditional_edges(
        "triage",
        route_after_triage,
        {"reproduce": "reproduce", "escalate": "escalate"},
    )
    builder.add_conditional_edges(
        "reproduce",
        route_after_reproduce,
        {"patch": "patch", "escalate": "escalate"},
    )
    builder.add_conditional_edges(
        "patch",
        route_after_patch,
        {"verify": "verify", "patch": "patch", "escalate": "escalate"},
    )
    builder.add_conditional_edges(
        "verify",
        route_after_verify,
        {"patch": "patch", "open_pr": "open_pr", "escalate": "escalate"},
    )
    builder.add_edge("open_pr", END)
    builder.add_edge("escalate", END)
    return builder.compile(checkpointer=checkpointer)


def route_start(state: IncidentState) -> str:
    stage = str(state.get("resume_from") or "triage")
    return stage if stage in {"triage", "reproduce", "patch", "verify", "open_pr"} else "triage"


def route_after_triage(state: IncidentState) -> str:
    return "reproduce" if state.get("root_cause_hypothesis") else "escalate"


def route_after_reproduce(state: IncidentState) -> str:
    return "patch" if state.get("repro_verified") else "escalate"


def route_after_patch(state: IncidentState) -> str:
    if state.get("patch_diff"):
        return "verify"
    if state.get("status") == "escalated":
        return "escalate"
    # Rejected diff: retry the patcher with the rejection reason as feedback.
    # The patcher escalates itself once the attempt budget is spent.
    return "patch"


def route_after_verify(state: IncidentState) -> str:
    if state.get("test_passed"):
        return "open_pr"
    if state.get("status") == "escalated":
        return "escalate"
    return "patch"
