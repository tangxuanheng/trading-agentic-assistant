from pprint import pprint

from .config import get_settings
from .graph.builder import build_graph
from .persistence.checkpointer import get_checkpointer
from .services.db import init_db
from .services.rag_pipeline import ensure_backfill_started


def main() -> None:
    settings = get_settings()
    init_db(settings.db_path)
    ensure_backfill_started()
    graph = build_graph(checkpointer=get_checkpointer(settings.db_path))

    session_id = "smoke-session"
    result = graph.invoke(
        {"session_id": session_id, "user_input": "AAPL 最新价多少"},
        config={"configurable": {"thread_id": session_id}},
    )
    pprint({"app": settings.app_name, "session_id": session_id, "state": result})


if __name__ == "__main__":
    main()
