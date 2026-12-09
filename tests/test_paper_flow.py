from contextlib import closing

import pandas as pd
import pytest
from langgraph.types import Command

import src.app.tools  # noqa: F401  registers all tools
from src.app.graph import builder
from src.app.persistence.checkpointer import get_checkpointer
from src.app.services.db import connect, init_db
from src.app.tools import market
from src.app.tools.registry import invoke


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
def _mock_market(monkeypatch: pytest.MonkeyPatch):
    frame = _history_frame()
    market._CACHE.clear()

    def fake_download(symbol: str, days: int, timeout_seconds: float) -> pd.DataFrame:
        assert symbol
        assert timeout_seconds > 0
        return frame.tail(days).copy()

    monkeypatch.setattr(market, "_download_history", fake_download)
    yield
    market._CACHE.clear()


def _fake_parse_intent(state: dict) -> dict:
    return {"intent": "research", "messages": []}


def _fake_research(state: dict) -> dict:
    return {
        "evidence": [
            {
                "tool": "get_quote",
                "symbol": "600519",
                "data": {"symbol": "600519", "price": 219.0, "currency": "CNY"},
            }
        ],
        "research_summary": {
            "query": state.get("user_input", ""),
            "summary": "mock research summary",
            "evidence": [
                {
                    "source": "get_quote:600519",
                    "snippet": "600519 price 219.0",
                    "confidence": 0.9,
                }
            ],
            "insufficient_evidence": False,
        },
        "tool_traces": [],
    }


@pytest.fixture
def paper_graph(tmp_path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "app.sqlite3"
    monkeypatch.setenv("DB_PATH", str(db_path))
    init_db(db_path).close()

    monkeypatch.setattr(builder, "parse_intent", _fake_parse_intent)
    monkeypatch.setattr(builder, "research", _fake_research)

    checkpointer = get_checkpointer(tmp_path / "checkpoints.sqlite3")
    return builder.build_graph(checkpointer=checkpointer), db_path


def _start(graph, thread_id: str):
    config = {"configurable": {"thread_id": thread_id}}
    state = graph.invoke(
        {"session_id": thread_id, "user_input": "帮我研究 600519，买入 5 股"},
        config=config,
    )
    interrupts = state["__interrupt__"]
    assert interrupts
    return config, interrupts[0].value


def _orders(db_path):
    with closing(connect(db_path)) as connection:
        return connection.execute(
            "SELECT * FROM paper_orders ORDER BY created_at"
        ).fetchall()


def _position(db_path, symbol: str):
    with closing(connect(db_path)) as connection:
        return connection.execute(
            """
            SELECT qty, avg_cost
            FROM paper_positions
            WHERE account_id = 'paper' AND symbol = ?
            """,
            (symbol,),
        ).fetchone()


def _approval_row(db_path, token: str):
    with closing(connect(db_path)) as connection:
        return connection.execute(
            "SELECT decision, used_at FROM approvals WHERE approval_token = ?",
            (token,),
        ).fetchone()


def test_approved_resume_executes_once(paper_graph) -> None:
    graph, db_path = paper_graph
    config, payload = _start(graph, "paper-approve")

    assert payload["risk_result"]["passed"] is True
    assert payload["proposal"]["symbol"] == "600519"
    assert payload["proposal"]["quantity"] == 5
    token = payload["approval_token"]

    result = graph.invoke(
        Command(resume={"approved": True, "token": token}), config=config
    )

    assert result["execution_result"]["status"] == "filled"
    assert result["execution_result"]["filled_qty"] == 5

    orders = _orders(db_path)
    assert len(orders) == 1
    assert orders[0]["symbol"] == "600519"
    assert orders[0]["qty"] == 5

    position = _position(db_path, "600519")
    assert position["qty"] == 5

    approval = _approval_row(db_path, token)
    assert approval["decision"] == "approved"
    assert approval["used_at"] is not None


def test_rejected_resume_executes_nothing(paper_graph) -> None:
    graph, db_path = paper_graph
    config, payload = _start(graph, "paper-reject")
    token = payload["approval_token"]

    result = graph.invoke(
        Command(resume={"approved": False, "token": token}), config=config
    )

    assert result.get("approval", {}).get("status") == "rejected"
    assert not result.get("execution_result")
    assert _orders(db_path) == []
    assert _position(db_path, "600519") is None

    approval = _approval_row(db_path, token)
    assert approval["decision"] == "rejected"
    assert approval["used_at"] is None


def test_duplicate_resume_does_not_execute_again(paper_graph) -> None:
    graph, db_path = paper_graph
    config, payload = _start(graph, "paper-duplicate")
    token = payload["approval_token"]
    proposal_id = payload["proposal"]["proposal_id"]

    first = graph.invoke(
        Command(resume={"approved": True, "token": token}), config=config
    )
    assert first["execution_result"]["status"] == "filled"
    used_at = _approval_row(db_path, token)["used_at"]
    assert used_at is not None

    graph.invoke(Command(resume={"approved": True, "token": token}), config=config)

    second = invoke(
        "execute_paper_trade",
        {"proposal_id": proposal_id, "approval_token": token, "price": 219.0},
    )
    assert second.status == "rejected"

    assert len(_orders(db_path)) == 1
    assert _approval_row(db_path, token)["used_at"] == used_at
