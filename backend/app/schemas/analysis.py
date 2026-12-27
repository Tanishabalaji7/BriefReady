"""Strict Pydantic schemas for client request analysis."""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

AmbiguityTag = Literal[
    "Subjective Adjective",
    "Missing Metric",
    "Hidden Scope Multiplier",
    "Contradiction",
    "Pending Dependency",
]

AnalysisMode = Literal["gemini", "fallback"]


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., description="Raw client request text, preserved verbatim.")

    @field_validator("text")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Client request text cannot be empty.")
        return value


# --- Raw AI Output Schemas (used to validate Gemini JSON before span matching) ---

class RawConfirmedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Optional[str] = None
    requirement: str = Field(..., min_length=1)
    evidence_phrase: str = Field(..., min_length=1)
    context_hint: Optional[str] = None


class RawUnclearItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Optional[str] = None
    requirement: str = Field(..., min_length=1)
    evidence_phrase: str = Field(..., min_length=1)
    ambiguity_tag: AmbiguityTag
    explanation: str = Field(..., min_length=1)
    context_hint: Optional[str] = None


class RawMissingItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Optional[str] = None
    decision: str = Field(..., min_length=1)
    why_it_matters: str = Field(..., min_length=1)


class RawQuestionItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Optional[str] = None
    question: str = Field(..., min_length=1)
    related_item_id: Optional[str] = None
    related_item_ids: list[str] = Field(default_factory=list)
    priority: int = Field(default=3, ge=1)
    reason: str = Field(..., min_length=1)
    category: str = Field(default="Clarification", min_length=1)


class RawAnalysisOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    confirmed: list[RawConfirmedItem] = Field(default_factory=list)
    unclear: list[RawUnclearItem] = Field(default_factory=list)
    missing: list[RawMissingItem] = Field(default_factory=list)
    questions: list[RawQuestionItem] = Field(default_factory=list)


# --- Validated API Response Schemas ---

class ConfirmedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    requirement: str = Field(..., min_length=1)
    evidence_phrase: str = Field(..., min_length=1)
    start: int = Field(..., ge=0)
    end: int = Field(..., gt=0)
    approved: bool = Field(default=False)


class UnclearItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    requirement: str = Field(..., min_length=1)
    evidence_phrase: str = Field(..., min_length=1)
    ambiguity_tag: AmbiguityTag
    explanation: str = Field(..., min_length=1)
    start: int = Field(..., ge=0)
    end: int = Field(..., gt=0)


class MissingItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    decision: str = Field(..., min_length=1)
    why_it_matters: str = Field(..., min_length=1)


class ClarificationQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    question: str = Field(..., min_length=1)
    related_item_id: Optional[str] = None
    related_item_ids: list[str] = Field(default_factory=list)
    priority: int = Field(..., ge=1)
    reason: str = Field(..., min_length=1)
    category: str = Field(..., min_length=1)


# --- Second-Pass Verification (Auditor) Schemas ---

VerificationVerdictValue = Literal["supported", "weak", "unsupported"]
VerificationStatus = Literal["completed", "unavailable"]
VerificationGapStatus = Literal["pending", "added", "dismissed"]
VerificationGapTag = Literal[
    "Subjective Adjective",
    "Missing Metric",
    "Hidden Scope Multiplier",
    "Contradiction",
    "Pending Dependency",
    "Missing Decision",
]


class RawVerificationVerdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    item_id: str = Field(..., min_length=1)
    verdict: VerificationVerdictValue
    reason: str = Field(..., min_length=1)


class RawVerificationMissed(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(..., min_length=1)
    evidence: str = ""
    tag_or_missing: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)


class RawVerificationOverlap(BaseModel):
    model_config = ConfigDict(extra="ignore")

    item_ids: list[str] = Field(default_factory=list)
    reason: str = Field(..., min_length=1)


class RawVerificationOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verdicts: list[RawVerificationVerdict] = Field(default_factory=list)
    missed: list[RawVerificationMissed] = Field(default_factory=list)
    overlaps: list[RawVerificationOverlap] = Field(default_factory=list)


class VerificationVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(..., min_length=1)
    verdict: VerificationVerdictValue
    reason: str = Field(..., min_length=1)


class VerificationMissedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    evidence: Optional[str] = None
    start: Optional[int] = Field(default=None, ge=0)
    end: Optional[int] = Field(default=None, gt=0)
    tag_or_missing: VerificationGapTag
    reason: str = Field(..., min_length=1)
    status: VerificationGapStatus = "pending"


class VerificationOverlap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_ids: list[str] = Field(..., min_length=2)
    reason: str = Field(..., min_length=1)


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: VerificationStatus = "unavailable"
    reason: Optional[str] = None
    verdicts: list[VerificationVerdict] = Field(default_factory=list)
    missed: list[VerificationMissedItem] = Field(default_factory=list)
    overlaps: list[VerificationOverlap] = Field(default_factory=list)
    dropped_count: int = Field(default=0, ge=0)
    supported_count: int = Field(default=0, ge=0)
    weak_count: int = Field(default=0, ge=0)
    unsupported_count: int = Field(default=0, ge=0)
    gaps_count: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    model: Optional[str] = None


class AnalyzeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_text: str
    confirmed: list[ConfirmedItem] = Field(default_factory=list)
    unclear: list[UnclearItem] = Field(default_factory=list)
    missing: list[MissingItem] = Field(default_factory=list)
    questions: list[ClarificationQuestion] = Field(default_factory=list)
    dropped_count: int = Field(default=0, ge=0)
    analysis_mode: AnalysisMode
    fallback_reason: Optional[str] = None
    verification: Optional[VerificationResult] = None

