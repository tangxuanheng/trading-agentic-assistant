"""Pydantic request/response models for every registered tool."""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Interval = Literal["1m", "5m", "30m", "1d", "1w", "1M"]
Adjust = Literal["none", "qfq", "hfq"]


class ToolError(BaseModel):
    code: str
    message: str
    retryable: bool = False
    provider: str | None = None
    details: dict[str, Any] | None = None


class QuoteQuery(BaseModel):
    symbol: str = Field(min_length=1)


class Quote(BaseModel):
    symbol: str
    price: float | None = None
    currency: str | None = None
    as_of: datetime | date | None = None
    prev_close: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: int | None = None
    amount: float | None = None
    pct_chg: float | None = None
    source: str | None = None
    is_stale: bool = False
    error: ToolError | None = None


class HistoryQuery(BaseModel):
    symbol: str = Field(min_length=1)
    interval: Interval = "1d"
    start: date | None = None
    end: date | None = None
    limit: int = Field(default=500, ge=1, le=5000)
    adjust: Adjust = "none"
    refresh: bool = False


class Bar(BaseModel):
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    ts: datetime | None = None
    amount: float | None = None


class HistoryResult(BaseModel):
    symbol: str
    bars: list[Bar] = Field(default_factory=list)
    interval: Interval = "1d"
    adjust: Adjust = "none"
    source: str | None = None
    fetched_at: datetime | None = None
    cache_hit: bool = False
    is_stale: bool = False
    warnings: list[str] = Field(default_factory=list)
    error: ToolError | None = None


class IndicatorQuery(BaseModel):
    symbol: str = Field(min_length=1)
    indicator: Literal["sma", "rsi"] = "sma"
    window: int = Field(default=20, ge=2, le=250)
    interval: Interval = "1d"


class IndicatorResult(BaseModel):
    symbol: str
    indicator: str
    value: float | None = None
    window: int
    error: ToolError | None = None


class InstrumentQuery(BaseModel):
    query: str = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=50)


class InstrumentInfo(BaseModel):
    symbol: str
    code: str
    name: str
    exchange: Literal["SH", "SZ", "BJ"]
    board: str | None = None
    status: str | None = None
    updated_at: datetime | None = None


class InstrumentResult(BaseModel):
    items: list[InstrumentInfo] = Field(default_factory=list)
    source: str | None = None
    cache_hit: bool = False
    error: ToolError | None = None


class NewsQuery(BaseModel):
    # Both fields may be empty: that means global market news.
    symbol: str | None = None
    query: str | None = None
    limit: int = Field(default=10, ge=1, le=100)
    since: date | None = None


class NewsItem(BaseModel):
    id: str
    title: str
    summary: str | None = None
    url: str | None = None
    source: str
    published_at: datetime | None = None
    symbol: str | None = None


class NewsResult(BaseModel):
    items: list[NewsItem] = Field(default_factory=list)
    source: str | None = None
    fetched_at: datetime | None = None
    cache_hit: bool = False
    error: ToolError | None = None


class ReportQuery(BaseModel):
    symbol: str = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=100)
    since: date | None = None


class ReportItem(BaseModel):
    id: str
    symbol: str
    title: str
    org: str | None = None
    rating: str | None = None
    publish_date: date | None = None
    eps_forecast: str | None = None
    pe_forecast: str | None = None
    url: str | None = None


class ReportResult(BaseModel):
    items: list[ReportItem] = Field(default_factory=list)
    source: str | None = None
    fetched_at: datetime | None = None
    cache_hit: bool = False
    error: ToolError | None = None


class CalendarQuery(BaseModel):
    start: date | None = None
    end: date | None = None


class TradeDay(BaseModel):
    date: date
    is_open: bool


class CalendarResult(BaseModel):
    days: list[TradeDay] = Field(default_factory=list)
    source: str | None = None
    fetched_at: datetime | None = None
    cache_hit: bool = False
    error: ToolError | None = None


class PortfolioQuery(BaseModel):
    account_id: str = "paper"


class Position(BaseModel):
    symbol: str
    qty: int = Field(gt=0)
    avg_cost: float = Field(ge=0)


class PortfolioSnapshot(BaseModel):
    account_id: str
    positions: list[Position] = Field(default_factory=list)
    error: ToolError | None = None


class DocQuery(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=3, ge=1, le=10)


class DocHit(BaseModel):
    document_name: str
    chunk: str
    score: float = Field(ge=0.0, le=1.0)
    kind: str | None = None
    symbol: str | None = None
    url: str | None = None
    published_at: datetime | None = None


class DocSearchResult(BaseModel):
    hits: list[DocHit] = Field(default_factory=list)


class TradeProposalInput(BaseModel):
    symbol: str = Field(min_length=1)
    side: Literal["buy", "sell"]
    qty: int = Field(gt=0)
    rationale: str = ""


class ExecuteTradeInput(BaseModel):
    proposal_id: str = Field(min_length=1)
    approval_token: str = Field(min_length=1)
    price: float | None = Field(default=None, gt=0)


class ExecuteTradeResult(BaseModel):
    order_id: str
    proposal_id: str
    status: Literal["filled", "rejected"]
    filled_qty: int = 0
    price: float = 0.0
    reason: str | None = None


MemoryType = Literal["user_preferences", "session_summaries"]


class MemoryWriteInput(BaseModel):
    key: str = Field(min_length=1, description="Preference key or session ID")
    text: str = Field(min_length=1, description="Preference value or session summary")
    memory_type: MemoryType = "user_preferences"
    user_id: str = Field(default="default", min_length=1)


class MemoryWriteResult(BaseModel):
    stored: bool


class MemoryQueryInput(BaseModel):
    query: str = Field(default="", description="Empty query returns all items in scope")
    top_k: int = Field(default=3, ge=1, le=10)
    memory_type: MemoryType | None = None
    user_id: str = Field(default="default", min_length=1)


class MemoryItem(BaseModel):
    key: str
    text: str
    memory_type: MemoryType


class MemoryQueryResult(BaseModel):
    items: list[MemoryItem] = Field(default_factory=list)
