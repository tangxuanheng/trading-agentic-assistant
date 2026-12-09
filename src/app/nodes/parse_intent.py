from ..graph.state import AgentState
from ..models.state_models import ParseIntentOutput
from ..observability.trace import traced
from ..services.llm import get_llm_client


@traced("parse_intent")
def parse_intent(state: AgentState) -> dict:
    user_input = state.get("user_input", "")
    classification = get_llm_client().classify_intent(user_input)
    messages = [
        {"role": "user", "content": user_input},
        {
            "role": "assistant",
            "content": f"intent={classification.intent.value}: {classification.reasoning}",
        },
    ]
    return ParseIntentOutput(
        intent=classification.intent,
        messages=messages,
    ).model_dump(mode="json")
