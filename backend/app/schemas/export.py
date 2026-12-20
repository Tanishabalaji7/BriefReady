"""Strict Pydantic schemas for PDF export."""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExportApprovedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)
    requirement: str = Field(..., min_length=1)
    evidence_phrase: Optional[str] = None
    source_type: Literal["original", "clarification_unclear", "clarification_missing"] = "original"
    original_question: Optional[str] = None
    client_answer: Optional[str] = None


class ExportUnclearItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)
    requirement: str = Field(..., min_length=1)
    evidence_phrase: Optional[str] = None
    ambiguity_tag: str = Field(..., min_length=1)
    explanation: str = Field(..., min_length=1)


class ExportMissingItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)
    decision: str = Field(..., min_length=1)
    why_it_matters: str = Field(..., min_length=1)


class ExportDeliverableItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str = Field(..., min_length=1)
    completed: bool = False


class ExportQuestionItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1)
    question: str = Field(..., min_length=1)
    related_item_id: Optional[str] = None
    related_item_ids: list[str] = Field(default_factory=list)
    priority: int = Field(default=1, ge=1)
    category: str = Field(default="Clarification")
    reason: Optional[str] = None


class ExportPdfRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_title: str = Field(default="Project Brief", max_length=200)
    summary_notes: Optional[str] = Field(default=None, max_length=5000)
    original_request: str = Field(..., min_length=1)
    analysis_mode: Literal["gemini", "fallback"] = "fallback"
    approved_requirements: list[ExportApprovedItem] = Field(default_factory=list)
    deliverables: list[ExportDeliverableItem] = Field(default_factory=list)
    unresolved_items: list[ExportUnclearItem] = Field(default_factory=list)
    missing_decisions: list[ExportMissingItem] = Field(default_factory=list)
    questions: list[ExportQuestionItem] = Field(default_factory=list)

    @field_validator("original_request")
    @classmethod
    def validate_original_request(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Original request text is required to export a brief.")
        return value

    @field_validator("project_title")
    @classmethod
    def normalize_title(cls, value: str) -> str:
        cleaned = value.strip()
        return cleaned if cleaned else "Project Brief"

