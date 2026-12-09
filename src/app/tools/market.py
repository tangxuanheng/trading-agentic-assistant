import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

from ..models.tool_schemas import (
    Bar,
    HistoryQuery,
    HistoryResult,
    IndicatorQuery,
    IndicatorResult,
    Quote,
    QuoteQuery,
    ToolError,
)
from .registry import Permission, tool

_CACHE_TTL_SECONDS = 300.0
_TIMEOUT_SECONDS = 5.0
_CACHE: dict[tuple[str, int], tuple[float, HistoryResult]] = {}
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="market-data")


def _normalize_symbol(symbol: str) -> str:
    normalized = symbol.strip().lower()
    for prefix in ("sh", "sz", "bj"):
        if normalized.startswith(prefix):
            return normalized[len(prefix) :]
    return normalized


def _download_history(symbol: str, days: int, timeout_seconds: float) -> Any:
    import akshare as ak

    end = date.today()
    start = end - timedelta(days=days)
    future = _EXECUTOR.submit(
        ak.stock_zh_a_hist_em,
        symbol=symbol,
        period="daily",
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
        adjust="",
    )
    try:
        return future.result(timeout=timeout_seconds)
    except TimeoutError:
        future.cancel()
        raise


def _frame_to_bars(frame: Any) -> list[Bar]:
    if frame is None or frame.empty:
        return []

    bars: list[Bar] = []
    for row in frame.to_dict("records"):
        close = float(row["收盘"])
        if not math.isfinite(close):
            continue
        raw_date = row["日期"]
        bar_date = (
            raw_date.date()
            if hasattr(raw_date, "date")
            else date.fromisoformat(str(raw_date)[:10])
        )
        raw_volume = row.get("成交量", 0)
        volume = (
            0
            if raw_volume is None or not math.isfinite(float(raw_volume))
            else int(raw_volume)
        )
        bars.append(
            Bar(
                date=bar_date,
                open=float(row["开盘"]),
                high=float(row["最高"]),
                low=float(row["最低"]),
                close=close,
                volume=volume,
            )
        )
    return bars


def _get_history(symbol: str, days: int) -> HistoryResult:
    key = (symbol, days)
    cached = _CACHE.get(key)
    if cached is not None:
        expires_at, result = cached
        if expires_at > time.monotonic():
            return result
        _CACHE.pop(key, None)

    try:
        frame = _download_history(symbol, days, _TIMEOUT_SECONDS)
    except TimeoutError as exc:
        return HistoryResult(
            symbol=symbol,
            error=ToolError(
                code="timeout",
                message=f"market data request exceeded {_TIMEOUT_SECONDS:g}s",
                retryable=True,
            ),
        )
    except Exception as exc:
        return HistoryResult(
            symbol=symbol,
            error=ToolError(
                code="network_error",
                message=f"{type(exc).__name__}: {exc}",
                retryable=True,
            ),
        )

    try:
        bars = _frame_to_bars(frame)
    except (KeyError, TypeError, ValueError) as exc:
        return HistoryResult(
            symbol=symbol,
            error=ToolError(code="data_error", message=str(exc)),
        )

    if not bars:
        return HistoryResult(
            symbol=symbol,
            error=ToolError(code="no_data", message="no daily bars returned"),
        )

    result = HistoryResult(symbol=symbol, bars=bars)
    _CACHE[key] = (time.monotonic() + _CACHE_TTL_SECONDS, result)
    return result


@tool(
    name="get_quote",
    description="Latest available A-share daily close from akshare (read-only).",
    permission=Permission.READ,
    args_model=QuoteQuery,
    result_model=Quote,
)
def get_quote(args: QuoteQuery) -> Quote:
    symbol = _normalize_symbol(args.symbol)
    history = _get_history(symbol, days=10)
    if history.error is not None:
        return Quote(symbol=symbol, error=history.error)

    latest = history.bars[-1]
    return Quote(
        symbol=symbol,
        price=latest.close,
        currency="CNY",
        as_of=latest.date,
    )


@tool(
    name="get_history",
    description="A-share daily OHLCV history from akshare with an in-memory TTL cache.",
    permission=Permission.READ,
    args_model=HistoryQuery,
    result_model=HistoryResult,
)
def get_history(args: HistoryQuery) -> HistoryResult:
    return _get_history(_normalize_symbol(args.symbol), args.days)


@tool(
    name="compute_indicator",
    description="Compute a simple SMA or RSI from cached akshare daily bars.",
    permission=Permission.READ,
    args_model=IndicatorQuery,
    result_model=IndicatorResult,
)
def compute_indicator(args: IndicatorQuery) -> IndicatorResult:
    symbol = _normalize_symbol(args.symbol)
    days = min(365, max(args.window * 3, args.window + 1))
    history = _get_history(symbol, days)
    base = {
        "symbol": symbol,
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
