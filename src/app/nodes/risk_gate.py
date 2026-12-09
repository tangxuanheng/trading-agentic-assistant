from ..config import get_settings
from ..graph.state import AgentState
from ..models.risk import RiskResult, RiskViolation
from ..models.state_models import RiskGateOutput
from ..models.tool_schemas import Position
from ..observability.trace import traced
from ..risk.rules import evaluate_proposal
from ..tools.registry import invoke


def _call(name: str, payload: dict) -> dict:
    try:
        result = invoke(name, payload)
        return {"tool": name, "ok": True, "data": result.model_dump(mode="json")}
    except Exception as exc:
        return {"tool": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _price_from(trace: dict) -> float | None:
    if trace.get("ok"):
        price = (trace.get("data") or {}).get("price")
        if price is not None:
            return float(price)
    return None


def _blocked(reason: str, tool_traces: list[dict]) -> dict:
    return RiskGateOutput(
        risk_result=RiskResult(
            passed=False,
            violations=[RiskViolation(code="portfolio_unavailable", message=reason)],
        ).model_dump(mode="json"),
        tool_traces=tool_traces,
    ).model_dump(mode="json")


@traced("risk_gate")
def risk_gate(state: AgentState) -> dict:
    """Apply hard risk constraints against the paper portfolio snapshot."""
    proposal = state.get("proposal")
    tool_traces: list[dict] = []

    if not proposal:
        return RiskGateOutput(
            risk_result=RiskResult(
                passed=False,
                violations=[
                    RiskViolation(code="missing_proposal", message="没有可评估的提案。")
                ],
            ).model_dump(mode="json"),
            tool_traces=tool_traces,
        ).model_dump(mode="json")

    portfolio_trace = _call("get_portfolio", {})
    tool_traces.append(portfolio_trace)
    portfolio_data = portfolio_trace.get("data") or {}
    if not portfolio_trace.get("ok") or portfolio_data.get("error"):
        error_payload = portfolio_data.get("error") or {}
        error = portfolio_trace.get("error") or error_payload.get(
            "message", "unknown error"
        )
        return _blocked(f"无法读取模拟盘持仓快照：{error}", tool_traces)

    positions = [
        Position.model_validate(item) for item in portfolio_data.get("positions", [])
    ]

    prices: dict[str, float] = {}
    for position in positions:
        quote_trace = _call("get_quote", {"symbol": position.symbol})
        tool_traces.append(quote_trace)
        price = _price_from(quote_trace)
        if price is not None:
            prices[position.symbol] = price

    symbol = str(proposal.get("symbol") or "").upper()
    if symbol and symbol not in prices:
        quote_trace = _call("get_quote", {"symbol": symbol})
        tool_traces.append(quote_trace)
        price = _price_from(quote_trace)
        if price is not None:
            prices[symbol] = price

    result = evaluate_proposal(
        proposal,
        positions=positions,
        prices=prices,
        account_equity=float(get_settings().paper_account_equity),
    )
    return RiskGateOutput(
        risk_result=result.model_dump(mode="json"), tool_traces=tool_traces
    ).model_dump(mode="json")
