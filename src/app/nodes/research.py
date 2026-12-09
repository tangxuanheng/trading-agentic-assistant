import re
from datetime import UTC, datetime
from typing import Any

from ..graph.state import AgentState
from ..models.state_models import Evidence, ResearchOutput, ResearchSummary
from ..observability.trace import traced
from ..services.llm import get_llm_client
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


def _to_evidence(tool_name: str, data: dict[str, Any]) -> list[Evidence]:
    if not data or data.get("error"):
        return []
    fetched_at = datetime.now(UTC)

    if tool_name == "search_docs":
        return [
            Evidence(
                source=f"search_docs:{hit['document_name']}",
                fetched_at=fetched_at,
                snippet=hit["chunk"],
                confidence=max(0.0, min(1.0, float(hit["score"]))),
            )
            for hit in data.get("hits", [])
            if hit.get("chunk")
        ]

    symbol = data.get("symbol", "UNKNOWN")
    source = f"{tool_name}:{symbol}"
    if tool_name == "get_quote" and data.get("price") is not None:
        snippet = (
            f"{symbol} 最新可得日收盘价为 {data['price']} "
            f"{data.get('currency') or ''}，日期 {data.get('as_of')}。"
        )
        return [Evidence(source=source, fetched_at=fetched_at, snippet=snippet, confidence=0.95)]

    if tool_name == "get_history" and data.get("bars"):
        bars = data["bars"]
        latest = bars[-1]
        snippet = (
            f"{symbol} 获取到 {len(bars)} 根日线；最新交易日 {latest['date']} "
            f"收盘价为 {latest['close']}。"
        )
        return [Evidence(source=source, fetched_at=fetched_at, snippet=snippet, confidence=0.9)]

    if tool_name == "compute_indicator" and data.get("value") is not None:
        snippet = (
            f"{symbol} 的 {data['indicator'].upper()}({data['window']}) "
            f"指标值为 {data['value']}。"
        )
        return [Evidence(source=source, fetched_at=fetched_at, snippet=snippet, confidence=0.9)]

    return []


@traced("research")
def research(state: AgentState) -> dict:
    """Gather grounded market/document evidence and produce a research summary."""
    user_input = state.get("user_input", "")
    symbols = _extract_symbols(user_input)
    traces: list[dict] = []
    raw_evidence: list[dict] = []
    structured_evidence: list[Evidence] = []

    trace = _call("search_docs", {"query": user_input, "top_k": 3})
    traces.append(trace)
    entry: dict = {"tool": "search_docs", "query": user_input}
    entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
    raw_evidence.append(entry)
    if trace["ok"]:
        structured_evidence.extend(_to_evidence("search_docs", trace["data"]))

    for symbol in symbols:
        for name, payload in (
            ("get_quote", {"symbol": symbol}),
            ("get_history", {"symbol": symbol, "days": 60}),
            ("compute_indicator", {"symbol": symbol, "indicator": "sma", "window": 20}),
        ):
            trace = _call(name, payload)
            traces.append(trace)
            entry = {"tool": name, "symbol": symbol}
            entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
            raw_evidence.append(entry)
            if trace["ok"]:
                structured_evidence.extend(_to_evidence(name, trace["data"]))

    insufficient = len(structured_evidence) < 2
    if insufficient:
        summary_text = "证据不足，无法形成可靠研究结论。"
    else:
        try:
            summary_text = get_llm_client().summarize_research(
                user_input, structured_evidence
            ).strip()
        except Exception:
            summary_text = ""
        if not summary_text:
            summary_text = "；".join(item.snippet for item in structured_evidence)

    summary = ResearchSummary(
        query=user_input,
        summary=summary_text,
        evidence=structured_evidence,
        insufficient_evidence=insufficient,
    )
    return ResearchOutput(
        research_summary=summary,
        evidence=raw_evidence,
        tool_traces=traces,
    ).model_dump(mode="json")
