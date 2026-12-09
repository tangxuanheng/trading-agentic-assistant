from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class Intent(str, Enum):
    QUERY = "query"
    RESEARCH = "research"
    PROPOSE = "propose"
    REVIEW = "review"


class IntentClassification(BaseModel):
    intent: Intent
    reasoning: str = ""


class ParseIntentOutput(BaseModel):
    intent: Intent
    messages: list[dict] = Field(default_factory=list)


class Evidence(BaseModel):
    source: str
    fetched_at: datetime
    snippet: str
    confidence: float = Field(ge=0.0, le=1.0)


class ResearchSummary(BaseModel):
    query: str
    summary: str
    evidence: list[Evidence] = Field(default_factory=list)
    insufficient_evidence: bool


class ResearchOutput(BaseModel):
    research_summary: ResearchSummary
    evidence: list[dict] = Field(default_factory=list)
    tool_traces: list[dict] = Field(default_factory=list)


class QueryOutput(BaseModel):
    evidence: list[dict] = Field(default_factory=list)
    tool_traces: list[dict] = Field(default_factory=list)


class ProposalOutput(BaseModel):
    proposal: dict | None = None


class RiskGateOutput(BaseModel):
    risk_result: dict | None = None
    tool_traces: list[dict] = Field(default_factory=list)


class ApprovalOutput(BaseModel):
    approval: dict | None = None


class ExecuteOutput(BaseModel):
    execution_result: dict | None = None


class ReviewOutput(BaseModel):
    review_notes: list[str] = Field(default_factory=list)
