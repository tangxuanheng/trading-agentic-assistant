import re

from ..graph.state import AgentState
from ..models.state_models import QueryOutput
from ..observability.trace import traced
from ..tools.registry import invoke

_INTERVAL_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("30分钟", "三十分钟", "30m"), "30m"),
    (("5分钟", "五分钟", "5m"), "5m"),
    (("1分钟", "一分钟", "1m"), "1m"),
    (("周线", "weekly", "周k"), "1w"),
    (("月线", "月k"), "1M"),
)
_NEWS_KEYWORDS = ("新闻", "资讯", "消息", "news")
_REPORT_KEYWORDS = ("研报", "评级", "目标价", "report")


def _extract_symbols(text: str) -> list[str]:
    tickers = re.findall(r"\b[A-Z]{1,6}\b", text.upper())
    codes = re.findall(r"\b\d{6}\b", text)
    seen: list[str] = []
    for symbol in tickers + codes:
        if symbol not in seen:
            seen.append(symbol)
    return seen[:3]


def _detect_interval(text: str) -> str:
    if "1M" in text:
        return "1M"
    lowered = text.lower()
    for keywords, interval in _INTERVAL_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return interval
    return "1d"


def _wants_news(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in _NEWS_KEYWORDS)


def _wants_reports(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in _REPORT_KEYWORDS)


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
    interval = _detect_interval(user_input)

    traces: list[dict] = []
    evidence: list[dict] = []

    for symbol in symbols:
        for name, payload in (
            ("get_quote", {"symbol": symbol}),
            (
                "get_history",
                {
                    "symbol": symbol,
                    "interval": interval,
                    "limit": 5 if interval == "1d" else 30,
                },
            ),
        ):
            trace = _call(name, payload)
            traces.append(trace)
            entry: dict = {"tool": name, "symbol": symbol}
            entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
            evidence.append(entry)

    if _wants_news(user_input):
        payload = (
            {"symbol": symbols[0], "limit": 5}
            if symbols
            else {"query": user_input, "limit": 5}
        )
        trace = _call("get_news", payload)
        traces.append(trace)
        entry = {"tool": "get_news"}
        entry.update({"symbol": symbols[0]} if symbols else {"query": user_input})
        entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
        evidence.append(entry)

    if _wants_reports(user_input) and symbols:
        trace = _call("search_reports", {"symbol": symbols[0], "limit": 5})
        traces.append(trace)
        entry = {"tool": "search_reports", "symbol": symbols[0]}
        entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
        evidence.append(entry)

    trace = _call("get_portfolio", {})
    traces.append(trace)
    entry = {"tool": "get_portfolio"}
    entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
    evidence.append(entry)

    return QueryOutput(evidence=evidence, tool_traces=traces).model_dump(mode="json")
