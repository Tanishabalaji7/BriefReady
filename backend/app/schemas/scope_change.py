"""Strict Pydantic schemas for Scope-Change Detection and Immutable Analysis Versions."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.history import HistoryRecord

VersionSource = Literal["initial", "approval", "reply_approved", "change_applied", "restore"]
ComparisonStatus = Literal["pending", "applied", "dismissed"]
ScopeDecisionType = Literal["accept_new", "accept_change", "mark_conflict", "dismiss"]
SuggestedScopeTag = Literal[
    "Subjective Adjective",
    "Missing Metric",
    "Hidden Scope Multiplier",
    "Pending Dependency",
    "Missing Decision",
]


# --- Raw Gemini Comparison Schemas ---


class RawScopeNewItem(BaseModel):
    title: str = Field(..., min_length=1)
    evidence: str = Field(..., min_length=1)
    explanation: str = Field(..., min_length=1)
    suggested_tag: str = "Hidden Scope Multiplier"


class RawScopeChangedItem(BaseModel):
    item_id: str = Field(..., min_length=1)
    evidence: str = Field(..., min_length=1)
    explanation: str = Field(..., min_length=1)
    proposed_wording: str = Field(..., min_length=1)


class RawScopeConflictItem(BaseModel):
    item_id: str = Field(..., min_length=1)
    evidence: str = Field(..., min_length=1)
    explanation: str = Field(..., min_length=1)


class RawScopeComparisonOutput(BaseModel):
    new: list[RawScopeNewItem] = Field(default_factory=list)
    changed: list[RawScopeChangedItem] = Field(default_factory=list)
    conflicts: list[RawScopeConflictItem] = Field(default_factory=list)


# --- Verified API Comparison Schemas ---


class ScopeNewItem(BaseModel):
    id: str
    title: str
    evidence: str
    start: int
    end: int
    explanation: str
    suggested_tag: SuggestedScopeTag = "Hidden Scope Multiplier"


class ScopeChangedItem(BaseModel):
    id: str
    item_id: str
    related_requirement: str
    evidence: str
    start: int
    end: int
    explanation: str
    proposed_wording: str


class ScopeConflictItem(BaseModel):
    id: str
    item_id: str
    related_requirement: str
    evidence: str
    start: int
    end: int
    explanation: str


class ScopeComparisonResult(BaseModel):
    new: list[ScopeNewItem] = Field(default_factory=list)
    changed: list[ScopeChangedItem] = Field(default_factory=list)
    conflicts: list[ScopeConflictItem] = Field(default_factory=list)
    dropped_count: int = 0
    analysis_mode: Literal["gemini", "fallback"] = "fallback"
    fallback_reason: Optional[str] = None
    summary: str = "No scope changes found."


class ScopeCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_text: str = Field(..., min_length=1, max_length=8000)

    @field_validator("message_text")
    @classmethod
    def validate_message_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("message_text cannot be empty.")
        if len(value) > 8000:
            raise ValueError("Client message must be 8000 characters or fewer.")
        return value


class ScopeComparisonRecord(BaseModel):
    id: str
    analysis_id: str
    message_text: str
    created_at: str
    status: ComparisonStatus
    result: ScopeComparisonResult
    decisions_applied: dict[str, ScopeDecisionType] = Field(default_factory=dict)


class ScopeDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_id: str = Field(..., min_length=1, max_length=32)
    decision: ScopeDecisionType


class ScopeApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: list[ScopeDecisionInput] = Field(..., min_length=1, max_length=50)


# --- Version History & Diff Schemas ---


class AnalysisVersionSummary(BaseModel):
    id: str
    analysis_id: str
    version_no: int
    created_at: str
    label: str
    source: VersionSource
    confirmed_count: int = 0
    approved_count: int = 0
    unclear_count: int = 0
    missing_count: int = 0


class AnalysisVersionRecord(AnalysisVersionSummary):
    snapshot_json: dict[str, Any] = Field(default_factory=dict)


class ScopeApplyResponse(BaseModel):
    comparison: ScopeComparisonRecord
    analysis: HistoryRecord
    version: AnalysisVersionSummary


class VersionDiffEntry(BaseModel):
    id: str
    category: Literal["confirmed", "unclear", "missing"]
    change_type: Literal["added", "removed", "changed"]
    label: str
    before: Optional[dict[str, Any]] = None
    after: Optional[dict[str, Any]] = None
    details: str


class VersionDiffResponse(BaseModel):
    analysis_id: str
    from_version: int
    to_version: int
    added: list[VersionDiffEntry] = Field(default_factory=list)
    removed: list[VersionDiffEntry] = Field(default_factory=list)
    changed: list[VersionDiffEntry] = Field(default_factory=list)
