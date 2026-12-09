import pandas as pd
import pytest

import src.app.tools  # noqa: F401  registers all tools on import
from src.app.graph.builder import build_graph
from src.app.services.db import init_db
from src.app.tools import market


def _history_frame() -> pd.DataFrame:
    closes = [100.0 + index for index in range(120)]
    return pd.DataFrame(
        {
            "日期": pd.date_range("2025-01-01", periods=120, freq="B"),
            "开盘": [close - 0.5 for close in closes],
            "收盘": closes,
            "最高": [close + 1.0 for close in closes],
            "最低": [close - 1.0 for close in closes],
            "成交量": [1000 + index for index in range(120)],
        }
    )


@pytest.fixture(autouse=True)
def _mock_market_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _history_frame()
    market._CACHE.clear()

    def fake_download(symbol: str, days: int, timeout_seconds: float) -> pd.DataFrame:
        assert symbol
        assert timeout_seconds > 0
        return frame.tail(days).copy()

    monkeypatch.setattr(market, "_download_history", fake_download)
    yield
    market._CACHE.clear()


@pytest.fixture(autouse=True)
def _seed_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "app.sqlite3"
    monkeypatch.setenv("DB_PATH", str(db_path))
    init_db(db_path).close()


def test_modules_import() -> None:
    import src.app.api.server  # noqa: F401
    import src.app.demo  # noqa: F401
    import src.app.evaluation.run_eval  # noqa: F401
    import src.app.main  # noqa: F401
    import src.app.persistence.checkpointer  # noqa: F401
    import src.app.services.db  # noqa: F401
    import src.app.services.llm  # noqa: F401
    import src.app.services.rag  # noqa: F401
    import src.app.tools  # noqa: F401


def test_query_branch_skips_proposal_and_risk() -> None:
    graph = build_graph()
    state = graph.invoke(
        {"session_id": "t-query", "user_input": "600519 最新价多少"},
        config={"configurable": {"thread_id": "t-query"}},
    )
    assert state["intent"] == "query"
    assert state.get("proposal") is None
    assert state.get("risk_result") is None
    assert isinstance(state.get("evidence"), list)
    assert state["evidence"]


def test_research_branch_emits_proposal_and_risk() -> None:
    graph = build_graph()
    state = graph.invoke(
        {"session_id": "t-research", "user_input": "帮我研究 600519"},
        config={"configurable": {"thread_id": "t-research"}},
    )
    assert state["intent"] == "research"
    assert state["proposal"] and state["proposal"]["symbol"]
    assert state["risk_result"] and "passed" in state["risk_result"]
    assert isinstance(state.get("evidence"), list)


def test_parse_intent_wires_llm_classification(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    import src.app.nodes  # noqa: F401  ensures the submodule is imported
    from src.app.models.state_models import Intent, IntentClassification

    parse_intent_module = sys.modules["src.app.nodes.parse_intent"]

    class _FakeLLM:
        def classify_intent(self, user_input: str) -> IntentClassification:
            return IntentClassification(intent=Intent.RESEARCH, reasoning="mocked llm")

    monkeypatch.setattr(parse_intent_module, "get_llm_client", lambda: _FakeLLM())
    output = parse_intent_module.parse_intent({"user_input": "anything"})
    assert output["intent"] == "research"
    assert output["messages"][-1]["role"] == "assistant"
