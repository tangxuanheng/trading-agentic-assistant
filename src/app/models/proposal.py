from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator


class ProposalEvidence(BaseModel):
    source: str
    snippet: str
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class TradeProposal(BaseModel):
    """Editable paper-trade proposal produced from research + user intent."""

    proposal_id: str = Field(default_factory=lambda: uuid4().hex)
    symbol: str
    side: Literal["buy", "sell"]
    quantity: int = Field(gt=0)
    order_type: Literal["market", "limit"] = "market"
    limit_price: float | None = Field(default=None, gt=0)
    reason: str = ""
    evidence: list[ProposalEvidence] = Field(default_factory=list)
    risk_notes: list[str] = Field(default_factory=list)
    status: Literal["proposed", "approved", "rejected", "executed"] = "proposed"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def _validate_order_type(self) -> "TradeProposal":
        if self.order_type == "limit" and self.limit_price is None:
            raise ValueError("limit order requires limit_price")
        if self.order_type == "market" and self.limit_price is not None:
            raise ValueError("market order must not set limit_price")
        return self
