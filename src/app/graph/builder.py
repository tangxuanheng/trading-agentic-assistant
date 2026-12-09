from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from ..nodes import approval, execute_paper, parse_intent, proposal, research, risk_gate
from ..nodes.query import query
from .routing import (
    route,
    route_after_approval,
    route_after_risk,
    route_by_intent,
)
from .state import AgentState


def build_graph(checkpointer: Any = None) -> CompiledStateGraph:
    """Assemble the state graph.

    Flow:
        parse_intent -> route
        route --query--> query -> END
        route --research--> research -> proposal -> risk_gate
            risk_gate --blocked--> END
            risk_gate --passed--> approval --approved--> execute_paper -> END
                                   approval --rejected--> END
    """
    graph = StateGraph(AgentState)

    graph.add_node("parse_intent", parse_intent)
    graph.add_node("route", route)
    graph.add_node("query", query)
    graph.add_node("research", research)
    graph.add_node("proposal", proposal)
    graph.add_node("risk_gate", risk_gate)
    graph.add_node("approval", approval)
    graph.add_node("execute_paper", execute_paper)

    graph.add_edge(START, "parse_intent")
    graph.add_edge("parse_intent", "route")
    graph.add_conditional_edges(
        "route",
        route_by_intent,
        {"query": "query", "research": "research"},
    )
    graph.add_edge("query", END)
    graph.add_edge("research", "proposal")
    graph.add_edge("proposal", "risk_gate")
    graph.add_conditional_edges(
        "risk_gate",
        route_after_risk,
        {"approval": "approval", "end": END},
    )
    graph.add_conditional_edges(
        "approval",
        route_after_approval,
        {"execute": "execute_paper", "end": END},
    )
    graph.add_edge("execute_paper", END)

    return graph.compile(checkpointer=checkpointer)
