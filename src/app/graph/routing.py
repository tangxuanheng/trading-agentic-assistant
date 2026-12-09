from ..observability.trace import traced
from .state import AgentState


@traced("route")
def route(state: AgentState) -> dict:
    """Pass-through node so the routing decision is observable and traced."""
    intent = state.get("intent")
    return {"intent": intent}


def route_by_intent(state: AgentState) -> str:
    """query branch goes straight to tools then END; research/propose/review go to research."""
    if state.get("intent") == "query":
        return "query"
    return "research"


def route_after_risk(state: AgentState) -> str:
    """Only risk-passed proposals reach human approval; everything else stops."""
    risk_result = state.get("risk_result") or {}
    return "approval" if risk_result.get("passed") else "end"


def route_after_approval(state: AgentState) -> str:
    """Only an explicit approval proceeds to paper execution."""
    approval = state.get("approval") or {}
    return "execute" if approval.get("status") == "approved" else "end"
