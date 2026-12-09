from ..graph.state import AgentState
from ..models.state_models import ExecuteOutput
from ..observability.trace import traced
from ..tools.registry import invoke


def _skipped(reason: str) -> dict:
    return ExecuteOutput(
        execution_result={"status": "skipped", "reason": reason}
    ).model_dump(mode="json")


@traced("execute_paper")
def execute_paper(state: AgentState) -> dict:
    """Execute only after an approved risk gate and a claimed approval token."""
    approval = state.get("approval") or {}
    risk_result = state.get("risk_result") or {}
    proposal = state.get("proposal") or {}

    if approval.get("status") != "approved":
        return _skipped("approval not granted")
    if not risk_result.get("passed"):
        return _skipped("risk gate did not pass")
    if not proposal.get("proposal_id") or not approval.get("token"):
        return _skipped("missing proposal id or approval token")

    payload: dict = {
        "proposal_id": proposal["proposal_id"],
        "approval_token": approval["token"],
    }
    if risk_result.get("order_price") is not None:
        payload["price"] = risk_result["order_price"]

    try:
        result = invoke("execute_paper_trade", payload)
    except Exception as exc:
        return ExecuteOutput(
            execution_result={
                "status": "rejected",
                "reason": f"{type(exc).__name__}: {exc}",
            }
        ).model_dump(mode="json")

    return ExecuteOutput(execution_result=result.model_dump(mode="json")).model_dump(
        mode="json"
    )
