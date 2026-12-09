from src.app.observability.trace import (
    clear_traces,
    recent_traces,
    span,
    trace_session,
    traced,
)


@traced("fake_node")
def _fake_node(state: dict) -> dict:
    with span("fake_node", tool="fake_tool", params={"symbol": "AAPL"}):
        pass
    return {"ok": True}


def test_memory_collector_filters_current_session() -> None:
    clear_traces()
    _fake_node({"session_id": "session-a", "user_input": "first"})
    _fake_node({"session_id": "session-b", "user_input": "second"})

    events = recent_traces(session_id="session-a")

    assert [event["node"] for event in events] == ["fake_node", "fake_node"]
    assert [event["tool"] for event in events] == ["fake_tool", None]
    assert all(event["session_id"] == "session-a" for event in events)
    assert events[0]["params"] == {"symbol": "AAPL"}
    assert events[0]["duration_ms"] >= 0
    assert events[1]["input_summary"]
    assert events[1]["output_summary"]
    assert events[1]["token_estimate"] > 0


def test_trace_session_scopes_direct_tool_events_and_clear() -> None:
    clear_traces()
    with trace_session("session-c"):
        with span("direct", tool="get_quote", params={"symbol": "MSFT"}):
            pass
    with trace_session("session-d"):
        with span("direct", tool="get_quote", params={"symbol": "SPY"}):
            pass

    clear_traces("session-c")

    assert recent_traces(session_id="session-c") == []
    remaining = recent_traces(session_id="session-d")
    assert len(remaining) == 1
    assert remaining[0]["params"]["symbol"] == "SPY"
