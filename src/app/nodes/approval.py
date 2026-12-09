from typing import Any

from langgraph.types import interrupt

from ..graph.state import AgentState
from ..models.state_models import ApprovalOutput
from ..observability.trace import traced
from ..services.approvals import (
    claim_decision,
    get_or_create_pending_token,
    persist_proposal,
)


def _decision(
    status: str,
    reason: str,
    proposal_id: str | None,
    token: str | None,
) -> dict:
    return ApprovalOutput(
        approval={
            "status": status,
            "reason": reason,
            "proposal_id": proposal_id,
            "token": token,
        }
    ).model_dump(mode="json")


def _parse_resume(value: Any) -> tuple[bool, str] | None:
    if not isinstance(value, dict):
        return None
    approved = value.get("approved")
    token = value.get("token")
    if not isinstance(approved, bool) or not isinstance(token, str) or not token:
        return None
    return approved, token


@traced("approval")
def approval(state: AgentState) -> dict:
    """Pause for a human decision and validate the one-time approval token."""
    proposal = state.get("proposal") or {}
    risk_result = state.get("risk_result") or {}
    proposal_id = proposal.get("proposal_id")

    if not proposal_id:
        return _decision("rejected", "no proposal to approve", None, None)
    if not risk_result.get("passed"):
        return _decision("rejected", "risk gate did not pass", proposal_id, None)

    try:
        persist_proposal(proposal, state.get("run_id"))
        token = get_or_create_pending_token(proposal_id)
    except Exception as exc:
        return _decision(
            "rejected", f"approval store unavailable: {exc}", proposal_id, None
        )

    decision = interrupt(
        {
            "proposal": proposal,
            "risk_result": risk_result,
            "approval_token": token,
            "resume_format": {"approved": True, "token": token},
        }
    )

    parsed = _parse_resume(decision)
    if parsed is None:
        return _decision("rejected", "invalid resume payload", proposal_id, token)
    approved, submitted_token = parsed
    if submitted_token != token:
        return _decision("rejected", "approval token mismatch", proposal_id, token)
    if not claim_decision(proposal_id, token, approved):
        return _decision(
            "rejected", "approval token already used or not pending", proposal_id, token
        )
    if not approved:
        return _decision("rejected", "human rejected the proposal", proposal_id, token)
    return _decision("approved", "human approved the proposal", proposal_id, token)
