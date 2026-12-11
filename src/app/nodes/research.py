import re
from datetime import UTC, datetime
from typing import Any

from ..graph.state import AgentState
from ..models.state_models import Evidence, ResearchOutput, ResearchSummary
from ..observability.trace import traced
from ..services.llm import get_llm_client
from ..tools.registry import invoke
from .query import _detect_interval, _wants_news, _wants_reports

_DOC_KIND_LABELS = {"news": "资讯", "report": "研报"}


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


def _news_evidence(data: dict[str, Any], fetched_at: datetime) -> list[Evidence]:
    items = data.get("items") or []
    symbol = next(
        (item.get("symbol") for item in items if item.get("symbol")), "global"
    )
    source = f"get_news:{symbol}"
    evidence: list[Evidence] = []
    for item in items:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        summary = (item.get("summary") or "").strip()
        snippet = f"{title}（{summary}）" if summary else title
        evidence.append(
            Evidence(
                source=source,
                fetched_at=fetched_at,
                snippet=snippet,
                confidence=0.7,
            )
        )
    return evidence


def _report_evidence(data: dict[str, Any], fetched_at: datetime) -> list[Evidence]:
    items = data.get("items") or []
    symbol = next(
        (item.get("symbol") for item in items if item.get("symbol")), "UNKNOWN"
    )
    source = f"search_reports:{symbol}"
    evidence: list[Evidence] = []
    for item in items:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        details: list[str] = []
        if item.get("org"):
            details.append(str(item["org"]))
        if item.get("rating"):
            details.append(f"评级：{item['rating']}")
        snippet = f"{title}（{'，'.join(details)}）" if details else title
        evidence.append(
            Evidence(
                source=source,
                fetched_at=fetched_at,
                snippet=snippet,
                confidence=0.7,
            )
        )
    return evidence


def _to_evidence(tool_name: str, data: dict[str, Any]) -> list[Evidence]:
    if not data or data.get("error"):
        return []
    fetched_at = datetime.now(UTC)

    if tool_name == "search_docs":
        evidence: list[Evidence] = []
        for hit in data.get("hits", []):
            chunk = hit.get("chunk") or ""
            if not chunk:
                continue
            label = _DOC_KIND_LABELS.get(hit.get("kind") or "")
            source = f"search_docs:{hit['document_name']}"
            if hit.get("url"):
                source = f"{source} {hit['url']}"
            evidence.append(
                Evidence(
                    source=source,
                    fetched_at=fetched_at,
                    snippet=f"[{label}] {chunk}" if label else chunk,
                    confidence=max(0.0, min(1.0, float(hit["score"]))),
                )
            )
        return evidence

    if tool_name == "get_news":
        return _news_evidence(data, fetched_at)

    if tool_name == "search_reports":
        return _report_evidence(data, fetched_at)

    symbol = data.get("symbol", "UNKNOWN")
    source = f"{tool_name}:{symbol}"
    if tool_name == "get_quote" and data.get("price") is not None:
        snippet = (
            f"{symbol} 最新价为 {data['price']} "
            f"{data.get('currency') or ''}，日期 {data.get('as_of')}。"
        )
        return [Evidence(source=source, fetched_at=fetched_at, snippet=snippet, confidence=0.95)]

    if tool_name == "get_history" and data.get("bars"):
        bars = data["bars"]
        latest = bars[-1]
        interval = data.get("interval", "1d")
        snippet = (
            f"{symbol} 获取到 {len(bars)} 根 {interval} K 线；"
            f"最新交易日 {latest['date']} 收盘价为 {latest['close']}。"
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
    interval = _detect_interval(user_input)
    history_limit = 120 if interval in ("1m", "5m", "30m") else 60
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
            ("get_history", {"symbol": symbol, "interval": interval, "limit": history_limit}),
            (
                "compute_indicator",
                {"symbol": symbol, "indicator": "sma", "window": 20, "interval": interval},
            ),
        ):
            trace = _call(name, payload)
            traces.append(trace)
            entry = {"tool": name, "symbol": symbol}
            entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
            raw_evidence.append(entry)
            if trace["ok"]:
                structured_evidence.extend(_to_evidence(name, trace["data"]))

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
        raw_evidence.append(entry)
        if trace["ok"]:
            structured_evidence.extend(_to_evidence("get_news", trace["data"]))

    if _wants_reports(user_input) and symbols:
        trace = _call("search_reports", {"symbol": symbols[0], "limit": 5})
        traces.append(trace)
        entry = {"tool": "search_reports", "symbol": symbols[0]}
        entry.update({"data": trace["data"]} if trace["ok"] else {"error": trace["error"]})
        raw_evidence.append(entry)
        if trace["ok"]:
            structured_evidence.extend(_to_evidence("search_reports", trace["data"]))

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
