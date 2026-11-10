from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

IncidentStatus = Literal["new", "reviewing", "resolved", "closed"]
IncidentSeverity = Literal["low", "medium", "high", "critical"]
IncidentCategory = Literal[
    "application",
    "database",
    "network",
    "authentication",
    "performance",
    "other",
]


class IncidentRequest(BaseModel):
    description: str = Field(min_length=1, max_length=10_000)


class KnowledgeCitation(BaseModel):
    source_id: str
    title: str
    url: str = Field(pattern=r"^https://")


class IncidentAnalysis(BaseModel):
    category: IncidentCategory
    severity: IncidentSeverity
    summary: str = Field(min_length=1)
    potential_causes: list[str] = Field(default_factory=list)
    troubleshooting_steps: list[str] = Field(default_factory=list)
    knowledge_sources: list[KnowledgeCitation] = Field(default_factory=list)
    requires_human_review: bool = True


class ReviewHistoryEntry(BaseModel):
    status: IncidentStatus
    reviewer: str | None = None
    notes: str | None = None
    changed_at: datetime


class IncidentRecord(BaseModel):
    id: int
    request_id: str
    description: str
    analysis: IncidentAnalysis
    created_at: datetime
    status: IncidentStatus = "new"
    reviewer: str | None = None
    review_notes: str | None = None
    updated_at: datetime | None = None
    resolved_at: datetime | None = None
    review_history: list[ReviewHistoryEntry] = Field(default_factory=list)


class IncidentReviewRequest(BaseModel):
    status: IncidentStatus
    reviewer: str = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=10_000)
