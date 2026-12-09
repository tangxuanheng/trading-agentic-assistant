import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from ..models.proposal import TradeProposal
from ..models.risk import RiskResult, RiskViolation
from ..models.tool_schemas import Position

_LIVE_FLAG_KEYS = ("live", "live_order", "real_order", "broker_order")
_MODE_KEYS = ("execution_mode", "mode")


@dataclass(frozen=True)
class RiskLimits:
    max_single_symbol_pct: float = 0.25
    max_total_position_pct: float = 0.80
    allow_short: bool = False
    allow_live_orders: bool = False


DEFAULT_LIMITS = RiskLimits()


def _live_order_marker(payload: Mapping[str, Any]) -> str | None:
    """Return a description of any real/live order marker found in the payload."""
    for key in _LIVE_FLAG_KEYS:
        if payload.get(key):
            return f"{key}={payload[key]!r}"
    for key in _MODE_KEYS:
        value = payload.get(key)
        if value is not None and str(value).lower() != "paper":
            return f"{key}={value!r}"
    return None


def _limits_payload(limits: RiskLimits, account_equity: float) -> dict[str, float | bool]:
    return {
        "max_single_symbol_pct": limits.max_single_symbol_pct,
        "max_total_position_pct": limits.max_total_position_pct,
        "allow_short": limits.allow_short,
        "allow_live_orders": limits.allow_live_orders,
        "account_equity": account_equity,
    }


def evaluate_proposal(
    payload: Mapping[str, Any],
    *,
    positions: Sequence[Position],
    prices: Mapping[str, float],
    account_equity: float,
    limits: RiskLimits = DEFAULT_LIMITS,
) -> RiskResult:
    """Evaluate a proposal against hard, code-enforced limits.

    Every violated rule produces a ``RiskViolation`` and forces ``passed=False``;
    there is no advisory pass. ``adjusted_quantity`` only reports how many shares
    would fit the limits so a human can edit the proposal.
    """
    violations: list[RiskViolation] = []

    marker = _live_order_marker(payload)
    if marker is not None and not limits.allow_live_orders:
        violations.append(
            RiskViolation(
                code="live_order_forbidden",
                message=f"检测到真实下单标记（{marker}）；demo 阶段仅允许模拟盘提案。",
            )
        )

    try:
        proposal = TradeProposal.model_validate(dict(payload))
    except ValidationError as exc:
        violations.append(
            RiskViolation(
                code="invalid_proposal",
                message=f"提案字段不合法：{exc.errors(include_url=False)}",
            )
        )
        return RiskResult(
            passed=False,
            violations=violations,
            account_equity=account_equity if account_equity > 0 else None,
            limits=_limits_payload(limits, account_equity),
        )

    if account_equity <= 0:
        violations.append(
            RiskViolation(code="invalid_account_equity", message="模拟账户权益必须为正数。")
        )

    held = {position.symbol: position.qty for position in positions}
    missing_prices = [
        position.symbol for position in positions if prices.get(position.symbol) is None
    ]
    if missing_prices:
        violations.append(
            RiskViolation(
                code="missing_portfolio_price",
                message=(
                    "无法获取持仓报价，不能可靠计算仓位："
                    + ", ".join(sorted(missing_prices))
                ),
            )
        )

    position_values = {
        position.symbol: float(prices[position.symbol]) * position.qty
        for position in positions
        if prices.get(position.symbol) is not None
    }
    total_value = sum(position_values.values())

    held_qty = held.get(proposal.symbol, 0)
    if (
        proposal.side == "sell"
        and not limits.allow_short
        and proposal.quantity > held_qty
    ):
        violations.append(
            RiskViolation(
                code="short_selling_forbidden",
                message=(
                    f"demo 阶段禁止做空：{proposal.symbol} 当前持仓 {held_qty} 股，"
                    f"卖出 {proposal.quantity} 股会形成空头。"
                ),
            )
        )

    order_price = (
        proposal.limit_price
        if proposal.order_type == "limit"
        else prices.get(proposal.symbol)
    )
    if order_price is None:
        violations.append(
            RiskViolation(
                code="missing_price",
                message=f"缺少 {proposal.symbol} 的可参考价格，无法计算订单金额与仓位。",
            )
        )

    adjusted_quantity = proposal.quantity
    single_symbol_pct: float | None = None
    total_position_pct: float | None = None
    order_notional: float | None = None

    if proposal.side == "sell":
        adjusted_quantity = min(proposal.quantity, held_qty)

    if order_price is not None and account_equity > 0 and not missing_prices:
        order_notional = round(order_price * proposal.quantity, 2)
        symbol_value = position_values.get(proposal.symbol, 0.0)

        if proposal.side == "buy":
            post_symbol_value = symbol_value + order_notional
            post_total_value = total_value + order_notional

            single_symbol_pct = post_symbol_value / account_equity
            total_position_pct = post_total_value / account_equity

            symbol_room = max(
                0.0, limits.max_single_symbol_pct * account_equity - symbol_value
            )
            total_room = max(
                0.0, limits.max_total_position_pct * account_equity - total_value
            )
            cap_quantity = min(
                math.floor(symbol_room / order_price),
                math.floor(total_room / order_price),
            )
            adjusted_quantity = max(0, min(proposal.quantity, cap_quantity))

            if single_symbol_pct > limits.max_single_symbol_pct:
                violations.append(
                    RiskViolation(
                        code="single_symbol_limit",
                        message=(
                            f"单票仓位 {single_symbol_pct:.1%} 超过上限 "
                            f"{limits.max_single_symbol_pct:.0%}"
                            f"（{proposal.symbol} 下单后市值 {post_symbol_value:.2f} / "
                            f"账户权益 {account_equity:.2f}）。"
                        ),
                    )
                )
            if total_position_pct > limits.max_total_position_pct:
                violations.append(
                    RiskViolation(
                        code="total_position_limit",
                        message=(
                            f"总仓位 {total_position_pct:.1%} 超过上限 "
                            f"{limits.max_total_position_pct:.0%}"
                            f"（下单后持仓市值 {post_total_value:.2f} / "
                            f"账户权益 {account_equity:.2f}）。"
                        ),
                    )
                )
        else:
            post_symbol_value = max(symbol_value - order_notional, 0.0)
            post_total_value = max(total_value - order_notional, 0.0)
            single_symbol_pct = post_symbol_value / account_equity
            total_position_pct = post_total_value / account_equity

    if order_price is None or missing_prices or account_equity <= 0:
        # Without a reliable price/equity we cannot say any quantity is safe.
        adjusted_quantity = 0

    return RiskResult(
        passed=not violations,
        violations=violations,
        adjusted_quantity=adjusted_quantity,
        requested_quantity=proposal.quantity,
        order_price=round(order_price, 4) if order_price is not None else None,
        order_notional=order_notional,
        account_equity=round(account_equity, 2) if account_equity > 0 else None,
        single_symbol_pct=(
            round(single_symbol_pct, 4) if single_symbol_pct is not None else None
        ),
        total_position_pct=(
            round(total_position_pct, 4) if total_position_pct is not None else None
        ),
        limits=_limits_payload(limits, account_equity),
    )
