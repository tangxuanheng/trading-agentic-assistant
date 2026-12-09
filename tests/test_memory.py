import sqlite3

import pytest

import src.app.tools  # noqa: F401
from src.app.models.tool_schemas import MemoryQueryInput, MemoryWriteInput
from src.app.nodes.proposal import proposal
from src.app.services.db import connect, init_db
from src.app.tools.memory import retrieve_memory, write_memory


@pytest.fixture(autouse=True)
def memory_db(tmp_path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "memory.sqlite3"
    monkeypatch.setenv("DB_PATH", str(db_path))
    init_db(db_path).close()
    return db_path


def test_memory_tools_store_preferences_and_session_summaries(memory_db) -> None:
    assert write_memory(
        MemoryWriteInput(key="max_quantity", text="7")
    ).stored is True
    assert write_memory(
        MemoryWriteInput(
            key="session-1",
            text="用户研究了 AAPL，未执行交易。",
            memory_type="session_summaries",
        )
    ).stored is True

    preferences = retrieve_memory(MemoryQueryInput(query="quantity"))
    summaries = retrieve_memory(
        MemoryQueryInput(query="AAPL", memory_type="session_summaries")
    )

    assert [(item.key, item.text) for item in preferences.items] == [
        ("max_quantity", "7")
    ]
    assert [item.key for item in summaries.items] == ["session-1"]
    with connect(memory_db) as connection:
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {"user_preferences", "session_summaries"} <= tables


def test_proposal_applies_quantity_and_default_symbol_preferences() -> None:
    write_memory(MemoryWriteInput(key="max_quantity", text="4"))
    write_memory(MemoryWriteInput(key="preferred_symbols", text="600519,AAPL"))

    capped = proposal(
        {
            "user_input": "买入 100 股 AAPL",
            "evidence": [
                {
                    "tool": "get_quote",
                    "symbol": "AAPL",
                    "data": {"symbol": "AAPL", "price": 200.0},
                }
            ],
        }
    )["proposal"]
    preferred = proposal({"user_input": "买入 3 股", "evidence": []})["proposal"]

    assert capped["symbol"] == "AAPL"
    assert capped["quantity"] == 4
    assert any("max_quantity=4" in note for note in capped["risk_notes"])
    assert preferred["symbol"] == "600519"
    assert preferred["quantity"] == 3
    assert any("默认标的 600519" in note for note in preferred["risk_notes"])


def test_memory_is_isolated_by_user() -> None:
    write_memory(MemoryWriteInput(key="max_quantity", text="4", user_id="alice"))

    result = retrieve_memory(MemoryQueryInput(user_id="bob"))

    assert result.items == []


def test_invalid_preference_does_not_create_invalid_quantity() -> None:
    write_memory(MemoryWriteInput(key="max_quantity", text="-1"))

    result = proposal({"user_input": "买入 3 股 AAPL", "evidence": []})["proposal"]

    assert result["quantity"] == 3
    assert any("无效" in note for note in result["risk_notes"])


def test_memory_database_remains_valid_sqlite(memory_db) -> None:
    with connect(memory_db) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert isinstance(connection, sqlite3.Connection)
