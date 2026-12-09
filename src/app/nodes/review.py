from ..graph.state import AgentState
from ..models.state_models import ReviewOutput
from ..observability.trace import traced


@traced("review")
def review(state: AgentState) -> dict:
    return ReviewOutput().model_dump()
