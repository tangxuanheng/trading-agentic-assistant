"""Reusable fake ``MarketDataService`` for offline tests (not pytest-collected)."""

from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo

from src.app.data.symbols import normalize_symbol
from src.app.models.tool_schemas import (
    Bar,
    CalendarQuery,
    CalendarResult,
    HistoryQuery,
    HistoryResult,
    InstrumentInfo,
    InstrumentQuery,
    InstrumentResult,
    NewsItem,
    NewsQuery,
    NewsResult,
    Quote,
    ReportItem,
    ReportQuery,
    ReportResult,
    ToolError,
    TradeDay,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _canonical(symbol: str) -> str:
    try:
        return normalize_symbol(symbol)
    except ValueError:
        return str(symbol).strip().upper()


def _business_dates(count: int, end: date | None = None) -> list[date]:
    cursor = end or date.today()
    days: list[date] = []
    while len(days) < max(count, 1):
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return list(reversed(days))


def _default_news_items(symbol: str | None) -> list[NewsItem]:
    return [
        NewsItem(
            id="news-1",
            title="测试新闻：公司披露年度经营数据",
            summary="fake 新闻摘要，仅用于离线测试。",
            url="https://example.com/news/1",
            source="fake",
            published_at=datetime.combine(
                _business_dates(1)[0], dt_time(9, 0), SHANGHAI
            ),
            symbol=symbol,
        )
    ]


def _default_report_items(symbol: str | None) -> list[ReportItem]:
    return [
        ReportItem(
            id="report-1",
            symbol=symbol or "600519.SH",
            title="测试研报：维持“买入”评级",
            org="测试证券",
            rating="买入",
            publish_date=_business_dates(1)[0],
            url="https://example.com/report/1",
        )
    ]


def _default_instruments() -> list[InstrumentInfo]:
    return [
        InstrumentInfo(
            symbol="600519.SH",
            code="600519",
            name="贵州茅台",
            exchange="SH",
            board="主板",
            status="正常",
            updated_at=datetime.now(SHANGHAI),
        )
    ]


class FakeMarketService:
    """Drop-in replacement that records every call and returns fixtures."""

    def __init__(
        self,
        *,
        price: float = 100.0,
        bars: list[Bar] | None = None,
        error: ToolError | str | None = None,
        news: list[NewsItem] | None = None,
        reports: list[ReportItem] | None = None,
        instruments: list[InstrumentInfo] | None = None,
        calendar: list[TradeDay] | None = None,
    ) -> None:
        self.price = price
        self.bars = bars
        if isinstance(error, str):
            error = ToolError(code=error, message=f"fake error: {error}")
        self.error = error
        self.news = news
        self.reports = reports
        self.instruments = instruments
        self.calendar = calendar
        self.calls: list[tuple[str, object]] = []

    def get_quote(self, symbol: str, refresh: bool = False) -> Quote:
        self.calls.append(("get_quote", symbol))
        canonical = _canonical(symbol)
        if self.error is not None:
            return Quote(symbol=canonical, currency="CNY", error=self.error)
        as_of = datetime.combine(_business_dates(1)[0], dt_time(15, 0), SHANGHAI)
        return Quote(
            symbol=canonical,
            price=self.price,
            currency="CNY",
            as_of=as_of,
            prev_close=self.price - 1.0,
            open=self.price - 0.5,
            high=self.price + 1.0,
            low=self.price - 1.5,
            volume=1000,
            amount=1_000_000.0,
            pct_chg=1.0,
            source="fake",
        )

    def get_history(self, query: HistoryQuery) -> HistoryResult:
        self.calls.append(("get_history", query))
        canonical = _canonical(query.symbol)
        if self.error is not None:
            return HistoryResult(
                symbol=canonical,
                interval=query.interval,
                adjust=query.adjust,
                error=self.error,
            )
        if self.bars is not None:
            bars = list(self.bars)
        else:
            bars = []
            for index, bar_date in enumerate(_business_dates(query.limit)):
                close = 100.0 + index
                bars.append(
                    Bar(
                        date=bar_date,
                        open=close - 0.5,
                        high=close + 1.0,
                        low=close - 1.0,
                        close=close,
                        volume=1000,
                        ts=datetime.combine(bar_date, dt_time(15, 0), SHANGHAI),
                    )
                )
        return HistoryResult(
            symbol=canonical,
            bars=bars,
            interval=query.interval,
            adjust=query.adjust,
            source="fake",
        )

    def get_news(self, query: NewsQuery) -> NewsResult:
        self.calls.append(("get_news", query))
        if self.error is not None:
            return NewsResult(error=self.error)
        symbol = _canonical(query.symbol) if query.symbol else None
        items = self.news if self.news is not None else _default_news_items(symbol)
        return NewsResult(items=list(items)[: query.limit], source="fake")

    def search_reports(self, query: ReportQuery) -> ReportResult:
        self.calls.append(("search_reports", query))
        if self.error is not None:
            return ReportResult(error=self.error)
        canonical = _canonical(query.symbol)
        items = (
            self.reports
            if self.reports is not None
            else _default_report_items(canonical)
        )
        return ReportResult(items=list(items)[: query.limit], source="fake")

    def search_instruments(self, query: InstrumentQuery) -> InstrumentResult:
        self.calls.append(("search_instruments", query))
        if self.error is not None:
            return InstrumentResult(error=self.error)
        items = (
            self.instruments
            if self.instruments is not None
            else _default_instruments()
        )
        return InstrumentResult(items=list(items)[: query.limit], source="fake")

    def get_trading_calendar(self, query: CalendarQuery) -> CalendarResult:
        self.calls.append(("get_trading_calendar", query))
        if self.error is not None:
            return CalendarResult(error=self.error)
        if self.calendar is not None:
            return CalendarResult(days=list(self.calendar), source="fake")
        start = query.start or date.today()
        end = query.end or start
        days: list[TradeDay] = []
        cursor = start
        while cursor <= end:
            days.append(TradeDay(date=cursor, is_open=cursor.weekday() < 5))
            cursor += timedelta(days=1)
        return CalendarResult(days=days, source="fake")
