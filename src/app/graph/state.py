import operator
from typing import Annotated, Any, TypedDict


class AgentState(TypedDict, total=False):
    """Shared graph state. Each node writes only the keys it owns.

    List-valued keys use ``operator.add`` reducers so contributions from
    multiple nodes (messages / evidence / tool_traces) accumulate instead of
    clobbering each other.
    """

    session_id: str
    run_id: str
    user_id: str
    user_input: str
    intent: str
    messages: Annotated[list[dict[str, Any]], operator.add]
    evidence: Annotated[list[dict[str, Any]], operator.add]
    research_summary: dict[str, Any] | None
    proposal: dict[str, Any] | None
    risk_result: dict[str, Any] | None
    approval: dict[str, Any] | None
    execution_result: dict[str, Any] | None
    tool_traces: Annotated[list[dict[str, Any]], operator.add]
    error: str | None
