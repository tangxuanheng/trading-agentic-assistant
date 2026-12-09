"""Pydantic request/response models for every registered tool."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class ToolError(BaseModel):
    code: str
    message: str
    retryable: bool = False


class QuoteQuery(BaseModel):
    symbol: str = Field(min_length=1)


class Quote(BaseModel):
    symbol: str
    price: float | None = None
    currency: str | None = None
    as_of: date | None = None
    error: ToolError | None = None


class HistoryQuery(BaseModel):
    symbol: str = Field(min_length=1)
    days: int = Field(default=30, ge=1, le=365)
    interval: Literal["1d"] = "1d"


class Bar(BaseModel):
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int


class HistoryResult(BaseModel):
    symbol: str
    bars: list[Bar] = Field(default_factory=list)
    error: ToolError | None = None


class IndicatorQuery(BaseModel):
    symbol: str = Field(min_length=1)
    indicator: Literal["sma", "rsi"] = "sma"
    window: int = Field(default=20, ge=2, le=250)


class IndicatorResult(BaseModel):
    symbol: str
    indicator: str
    value: float | None = None
    window: int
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
