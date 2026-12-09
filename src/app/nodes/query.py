import re

from ..graph.state import AgentState
from ..models.state_models import QueryOutput
from ..observability.trace import traced
from ..tools.registry import invoke


def _extract_symbols(text: str) -> list[str]:
    tickers = re.findall(r"\b[A-Z]{1,6}\b", text.upper())
    codes = re.findall(r"\b\d{6}\b", text)
    seen: list[str] = []
    for symbol in tickers + codes:
        if symbol not in seen:
            seen.append(symbol)
    return seen[:3]


def _call(name: str, payload: dict) -> dict:
    try:
        result = invoke(name, payload)
        return {"tool": name, "ok": True, "data": result.model_dump(mode="json")}
    except Exception as exc:
        return {"tool": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


@traced("query")
def query(state: AgentState) -> dict:
    """Read-only lookup branch: quotes, recent history, and paper portfolio."""
    user_input = state.get("user_input", "")
    symbols = _extract_symbols(user_input)

    traces: list[dict] = []
    evidence: list[dict] = []

    for symbol in symbols:
        for name, payload in (
            ("get_quote", {"symbol": symbol}),
            ("get_history", {"symbol": symbol, "days": 5}),
        ):
            trace = _call(name, payload)
            traces.append(trace)
            entry: dict = {"tool": name, "symbol": symbol}
            entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
            evidence.append(entry)

    trace = _call("get_portfolio", {})
    traces.append(trace)
    entry = {"tool": "get_portfolio"}
    entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
    evidence.append(entry)

    return QueryOutput(evidence=evidence, tool_traces=traces).model_dump(mode="json")
