"""Read-only news, research-report, instrument and trading-calendar tools."""

from ..models.tool_schemas import (
    CalendarQuery,
    CalendarResult,
    InstrumentQuery,
    InstrumentResult,
    NewsQuery,
    NewsResult,
    ReportQuery,
    ReportResult,
)
from .market import get_service
from .registry import Permission, tool


@tool(
    name="get_news",
    description=(
        "Financial news for a symbol or a keyword, deduplicated and cached "
        "locally (read-only)."
    ),
    permission=Permission.READ,
    args_model=NewsQuery,
    result_model=NewsResult,
)
def get_news(args: NewsQuery) -> NewsResult:
    return get_service().get_news(args)


@tool(
    name="search_reports",
    description=(
        "Broker research reports for a symbol, newest first, with org/rating "
        "and locally cached fallback (read-only)."
    ),
    permission=Permission.READ,
    args_model=ReportQuery,
    result_model=ReportResult,
)
def search_reports(args: ReportQuery) -> ReportResult:
    return get_service().search_reports(args)


@tool(
    name="search_instrument",
    description=(
        "Search A-share instruments by code, code.exchange, sh/sz/bj prefix or "
        "Chinese name (read-only)."
    ),
    permission=Permission.READ,
    args_model=InstrumentQuery,
    result_model=InstrumentResult,
)
def search_instrument(args: InstrumentQuery) -> InstrumentResult:
    return get_service().search_instruments(args)


@tool(
    name="get_trading_calendar",
    description="Trading calendar (open/closed days) for a date range (read-only).",
    permission=Permission.READ,
    args_model=CalendarQuery,
    result_model=CalendarResult,
)
def get_trading_calendar(args: CalendarQuery) -> CalendarResult:
    return get_service().get_trading_calendar(args)
