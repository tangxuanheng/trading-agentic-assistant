from pydantic import BaseModel, Field


class RiskViolation(BaseModel):
    code: str
    message: str


class RiskResult(BaseModel):
    """Hard risk-gate outcome. ``passed`` is only true when no rule is violated."""

    passed: bool
    violations: list[RiskViolation] = Field(default_factory=list)
    adjusted_quantity: int = 0
    requested_quantity: int = 0
    order_price: float | None = None
    order_notional: float | None = None
    account_equity: float | None = None
    single_symbol_pct: float | None = None
    total_position_pct: float | None = None
    limits: dict[str, float | bool] = Field(default_factory=dict)
