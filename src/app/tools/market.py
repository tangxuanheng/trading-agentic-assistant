"""Market data tools backed by the shared :class:`MarketDataService`."""

from ..data.service import MarketDataService, get_market_service
from ..data.symbols import normalize_symbol
from ..models.tool_schemas import (
    HistoryQuery,
    HistoryResult,
    IndicatorQuery,
    IndicatorResult,
    Quote,
    QuoteQuery,
    ToolError,
)
from .registry import Permission, tool

_SERVICE: MarketDataService | None = None


def get_service() -> MarketDataService:
    """Return the injected service or lazily create the process-wide one."""
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = get_market_service()
    return _SERVICE


def set_service(service: MarketDataService | None) -> None:
    """Inject a service (tests/evaluation); ``None`` restores lazy creation."""
    global _SERVICE
    _SERVICE = service


def _normalize_symbol(symbol: str) -> str:
    """Backward-compatible alias; canonicalization now happens in the service."""
    return normalize_symbol(symbol)


@tool(
    name="get_quote",
    description=(
        "Latest intraday A-share quote from a multi-source provider chain "
        "(tencent/sina/akshare) with a local cache (read-only)."
    ),
    permission=Permission.READ,
    args_model=QuoteQuery,
    result_model=Quote,
)
def get_quote(args: QuoteQuery) -> Quote:
    return get_service().get_quote(args.symbol)


@tool(
    name="get_history",
    description=(
        "A-share OHLCV history for 1m/5m/30m/1d/1w/1M intervals and "
        "none/qfq/hfq adjustments, served from the local SQLite cache with "
        "incremental sync (read-only)."
    ),
    permission=Permission.READ,
    args_model=HistoryQuery,
    result_model=HistoryResult,
)
def get_history(args: HistoryQuery) -> HistoryResult:
    return get_service().get_history(args)


@tool(
    name="compute_indicator",
    description=(
        "Compute SMA or RSI on multi-period history fetched through the shared "
        "market data service (read-only)."
    ),
    permission=Permission.READ,
    args_model=IndicatorQuery,
    result_model=IndicatorResult,
)
def compute_indicator(args: IndicatorQuery) -> IndicatorResult:
    limit = min(5000, max(args.window * 3, args.window + 1))
    query = HistoryQuery(symbol=args.symbol, interval=args.interval, limit=limit)
    history = get_service().get_history(query)
    base = {
        "symbol": history.symbol or args.symbol,
        "indicator": args.indicator,
        "window": args.window,
    }
    if history.error is not None:
        return IndicatorResult(**base, error=history.error)

    required = args.window + (1 if args.indicator == "rsi" else 0)
    if len(history.bars) < required:
        return IndicatorResult(
            **base,
            error=ToolError(
                code="insufficient_data",
                message=f"need {required} bars, got {len(history.bars)}",
            ),
        )

    closes = [bar.close for bar in history.bars]
    if args.indicator == "sma":
        value = sum(closes[-args.window :]) / args.window
    else:
        changes = [
            current - previous
            for previous, current in zip(closes, closes[1:], strict=False)
        ][-args.window :]
        average_gain = sum(max(change, 0.0) for change in changes) / args.window
        average_loss = sum(max(-change, 0.0) for change in changes) / args.window
        if average_gain == 0 and average_loss == 0:
            value = 50.0
        elif average_loss == 0:
            value = 100.0
        else:
            relative_strength = average_gain / average_loss
            value = 100 - (100 / (1 + relative_strength))

    return IndicatorResult(**base, value=value)
