"""Strict Pydantic schemas for Analysis History endpoints."""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

HistoryStatus = Literal["in_review", "approved"]


class HistoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_text: str = Field(..., min_length=1)
    title: Optional[str] = Field(default=None, max_length=120)
    result_json: Optional[dict[str, Any]] = None
    approvals_json: dict[str, Any] = Field(default_factory=dict)
    status: HistoryStatus = "in_review"

    @field_validator("original_text")
    @classmethod
    def validate_original_text(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("original_text cannot be empty.")
        return value


class HistoryUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approvals_json: dict[str, Any] = Field(default_factory=dict)
    status: HistoryStatus = "in_review"
    result_json: Optional[dict[str, Any]] = None
    title: Optional[str] = Field(default=None, max_length=120)


class HistorySummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    created_at: str
    updated_at: str
    status: HistoryStatus
    confirmed_count: int = 0
    unclear_count: int = 0
    missing_count: int = 0
    approved_count: int = 0
    has_results: bool = False
    matched_snippet: Optional[str] = None
    pending_scope_changes: int = 0


class HistoryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    created_at: str
    updated_at: str
    title: str
    original_text: str
    result_json: Optional[dict[str, Any]] = None
    approvals_json: dict[str, Any] = Field(default_factory=dict)
    status: HistoryStatus


class HistoryCreateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    created_at: str
    updated_at: str
    status: HistoryStatus


class HistoryDuplicateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    original_text: str
    created_at: str
    updated_at: str
    status: HistoryStatus
