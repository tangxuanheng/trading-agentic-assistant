import re

from ..graph.state import AgentState
from ..models.proposal import ProposalEvidence, TradeProposal
from ..models.state_models import ProposalOutput
from ..observability.trace import traced
from ..tools.registry import invoke

DEFAULT_SYMBOL = "AAPL"
DEFAULT_QUANTITY = 10
MAX_EVIDENCE_ITEMS = 5

_MARKET_TOOLS = {"get_quote", "get_history", "compute_indicator"}
_SELL_KEYWORDS = ("卖出", "减仓", "清仓", "sell")


def _symbols_from_text(text: str) -> list[str]:
    upper = text.upper()
    tickers = re.findall(r"(?<![A-Z])([A-Z]{1,6})(?![A-Z])", upper)
    codes = re.findall(r"(?<!\d)(\d{6})(?!\d)", upper)
    seen: list[str] = []
    for symbol in tickers + codes:
        if symbol not in seen:
            seen.append(symbol)
    return seen


def _pick_symbol(
    evidence: list[dict], user_input: str, default_symbol: str = DEFAULT_SYMBOL
) -> tuple[str, bool]:
    for item in evidence:
        symbol = item.get("symbol")
        if symbol and item.get("tool") in _MARKET_TOOLS:
            return str(symbol).upper(), False
    symbols = _symbols_from_text(user_input)
    if symbols:
        return symbols[0], False
    return default_symbol, True


def _reference_price(evidence: list[dict], symbol: str) -> float | None:
    for item in evidence:
        if str(item.get("symbol", "")).upper() != symbol:
            continue
        data = item.get("data") or {}
        if item.get("tool") == "get_quote" and data.get("price") is not None:
            return float(data["price"])
    for item in evidence:
        if str(item.get("symbol", "")).upper() != symbol:
            continue
        data = item.get("data") or {}
        if item.get("tool") == "get_history" and data.get("bars"):
            return float(data["bars"][-1]["close"])
    return None


def _pick_side(user_input: str) -> str:
    lowered = user_input.lower()
    return "sell" if any(keyword in lowered for keyword in _SELL_KEYWORDS) else "buy"


def _pick_quantity(user_input: str) -> tuple[int, bool]:
    match = re.search(r"(\d+)\s*(?:股|手|shares?)", user_input, re.IGNORECASE)
    if match and int(match.group(1)) > 0:
        return int(match.group(1)), False
    return DEFAULT_QUANTITY, True


def _pick_order(
    user_input: str, reference_price: float | None
) -> tuple[str, float | None, str | None]:
    lowered = user_input.lower()
    wants_limit = "限价" in user_input or "limit" in lowered
    wants_market = "市价" in user_input or "market" in lowered
    if not wants_limit or wants_market:
        return "market", None, None

    match = re.search(r"限价\s*([0-9]+(?:\.[0-9]+)?)", user_input)
    if match:
        return "limit", float(match.group(1)), None
    if reference_price is not None:
        return "limit", reference_price, "限价单未指定价格，已使用最新可得价格作为可编辑默认值。"
    return "market", None, "限价单缺少可参考价格，已回退为市价单。"


def _build_evidence(
    research_summary: dict, raw_evidence: list[dict]
) -> list[ProposalEvidence]:
    items: list[ProposalEvidence] = []
    for item in research_summary.get("evidence") or []:
        if item.get("source") and item.get("snippet"):
            items.append(
                ProposalEvidence(
                    source=str(item["source"]),
                    snippet=str(item["snippet"]),
                    confidence=item.get("confidence"),
                )
            )

    for item in raw_evidence:
        if len(items) >= MAX_EVIDENCE_ITEMS:
            break
        tool = item.get("tool")
        symbol = item.get("symbol") or "UNKNOWN"
        data = item.get("data") or {}
        if tool == "get_quote" and data.get("price") is not None:
            items.append(
                ProposalEvidence(
                    source=f"get_quote:{symbol}",
                    snippet=f"{symbol} 最新价 {data['price']}。",
                )
            )
        elif tool == "get_history" and data.get("bars"):
            interval = data.get("interval", "1d")
            items.append(
                ProposalEvidence(
                    source=f"get_history:{symbol}",
                    snippet=(
                        f"{symbol} 获取到 {len(data['bars'])} 根 {interval} K 线，"
                        f"最新收盘价 {data['bars'][-1]['close']}。"
                    ),
                )
            )
        elif tool == "search_docs":
            for hit in (data.get("hits") or [])[:2]:
                if hit.get("chunk"):
                    items.append(
                        ProposalEvidence(
                            source=f"search_docs:{hit.get('document_name', 'unknown')}",
                            snippet=str(hit["chunk"]),
                            confidence=hit.get("score"),
                        )
                    )
        elif tool == "get_news":
            news_items = data.get("items") or []
            news_symbol = next(
                (row.get("symbol") for row in news_items if row.get("symbol")), symbol
            )
            for row in news_items[:2]:
                title = (row.get("title") or "").strip()
                if not title:
                    continue
                summary = (row.get("summary") or "").strip()
                snippet = f"{title}（{summary}）" if summary else title
                items.append(
                    ProposalEvidence(
                        source=f"get_news:{news_symbol}",
                        snippet=snippet,
                    )
                )
        elif tool == "search_reports":
            report_items = data.get("items") or []
            report_symbol = next(
                (row.get("symbol") for row in report_items if row.get("symbol")), symbol
            )
            for row in report_items[:2]:
                title = (row.get("title") or "").strip()
                if not title:
                    continue
                details: list[str] = []
                if row.get("org"):
                    details.append(str(row["org"]))
                if row.get("rating"):
                    details.append(f"评级：{row['rating']}")
                snippet = f"{title}（{'，'.join(details)}）" if details else title
                items.append(
                    ProposalEvidence(
                        source=f"search_reports:{report_symbol}",
                        snippet=snippet,
                    )
                )
    seen: set[tuple[str, str]] = set()
    unique: list[ProposalEvidence] = []
    for item in items:
        key = (item.source, item.snippet)
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique[:MAX_EVIDENCE_ITEMS]


@traced("proposal")
def proposal(state: AgentState) -> dict:
    """Turn research evidence and user intent into an editable trade proposal.

    Vague input never blocks the graph: missing symbol / quantity / order type
    fall back to concrete, editable defaults that are called out in risk_notes.
    """
    user_input = state.get("user_input", "")
    raw_evidence = state.get("evidence") or []
    research_summary = state.get("research_summary") or {}

    memory_result = invoke(
        "retrieve_memory",
        {
            "query": "",
            "top_k": 10,
            "memory_type": "user_preferences",
            "user_id": state.get("user_id", "default"),
        },
    )
    preferences = {item.key: item.text for item in memory_result.items}
    preferred_symbols = [
        value.strip().upper()
        for value in re.split(r"[\s,，;；]+", preferences.get("preferred_symbols", ""))
        if re.fullmatch(r"(?:[A-Za-z]{1,6}|\d{6})", value.strip())
    ]
    default_symbol = preferred_symbols[0] if preferred_symbols else DEFAULT_SYMBOL
    preference_notes: list[str] = []

    symbol, symbol_defaulted = _pick_symbol(raw_evidence, user_input, default_symbol)
    reference_price = _reference_price(raw_evidence, symbol)
    side = _pick_side(user_input)
    quantity, quantity_defaulted = _pick_quantity(user_input)
    max_quantity_text = preferences.get("max_quantity")
    if max_quantity_text is not None:
        try:
            max_quantity = int(max_quantity_text)
            if max_quantity <= 0:
                raise ValueError
        except ValueError:
            preference_notes.append(
                f"忽略无效的 max_quantity 偏好值 {max_quantity_text!r}，应为正整数。"
            )
        else:
            if quantity > max_quantity:
                preference_notes.append(
                    f"按用户偏好 max_quantity={max_quantity}，数量从 {quantity} 调整为 {max_quantity}。"
                )
                quantity = max_quantity
    order_type, limit_price, order_note = _pick_order(user_input, reference_price)

    reason = str(research_summary.get("summary") or "").strip()
    if not reason:
        reason = (
            f"根据用户意图生成：{user_input.strip() or '未提供明确意图'}"
            "（参数为可编辑默认值）"
        )

    risk_notes: list[str] = list(preference_notes)
    if symbol_defaulted:
        risk_notes.append(
            f"未识别到明确标的，已使用默认标的 {symbol}，请人工确认或编辑。"
        )
    if quantity_defaulted:
        risk_notes.append(
            f"未识别到明确数量，已使用默认数量 {DEFAULT_QUANTITY}，请人工确认或编辑。"
        )
    if reference_price is None:
        risk_notes.append("缺少可用的最新行情价格，市价单将按执行时可得价格估算。")
    if order_note:
        risk_notes.append(order_note)
    if side == "sell":
        risk_notes.append("demo 阶段禁止做空，卖出仅允许在现有持仓范围内减仓。")
    if research_summary.get("insufficient_evidence"):
        risk_notes.append("研究证据不足，提案主要基于用户意图默认值生成。")
    risk_notes.append("模拟盘提案，执行前必须通过风控与人工审批。")

    proposal = TradeProposal(
        symbol=symbol,
        side=side,
        quantity=quantity,
        order_type=order_type,
        limit_price=limit_price,
        reason=reason,
        evidence=_build_evidence(research_summary, raw_evidence),
        risk_notes=risk_notes,
    )
    return ProposalOutput(proposal=proposal.model_dump(mode="json")).model_dump(mode="json")
