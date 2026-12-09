import uuid

from .config import get_settings
from .graph.builder import build_graph
from .observability.trace import clear_traces, recent_traces
from .persistence.checkpointer import get_checkpointer
from .services.db import init_db


def _session(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def run_example(graph, session_id: str, user_input: str) -> None:
    clear_traces()
    state = graph.invoke(
        {"session_id": session_id, "user_input": user_input},
        config={"configurable": {"thread_id": session_id}},
    )

    print("\n" + "=" * 64)
    print(f"SESSION {session_id} | input: {user_input}")
    print("-" * 64)
    print(f"intent        : {state.get('intent')}")
    print(f"evidence items: {len(state.get('evidence') or [])}")
    print(f"tool_traces   : {len(state.get('tool_traces') or [])}")
    if state.get("proposal"):
        print(f"proposal      : {state['proposal']}")
    if state.get("risk_result"):
        print(f"risk_result   : {state['risk_result']}")
    print("--- trace log ---")
    for event in recent_traces():
        err = f" ERR={event['error']}" if event["error"] else ""
        print(
            f"  {event['timestamp'][11:19]}  {event['node']:<18} "
            f"{event['duration_ms']:>7.2f}ms  tok={event['token_estimate']:>4}{err}"
        )


def main() -> None:
    settings = get_settings()
    init_db(settings.db_path)
    graph = build_graph(checkpointer=get_checkpointer(settings.db_path))

    run_example(graph, _session("demo-query"), "600519 最新价多少")
    run_example(graph, _session("demo-research"), "帮我研究 600519")


if __name__ == "__main__":
    main()
