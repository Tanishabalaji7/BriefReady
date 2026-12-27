"""Pydantic schemas for Client Clarification Links and Pending Approval queue."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.schemas.history import HistoryRecord

DEFAULT_CLIENT_TITLE = "Project clarification questions"


class CreateClarificationLinkRequest(BaseModel):
    expires_in_days: Literal[1, 3, 7] = 7
    client_title: Optional[str] = Field(default=None, max_length=200)
    intro_message: Optional[str] = Field(default=None, max_length=500)

    @field_validator("client_title")
    @classmethod
    def normalize_client_title(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) > 200:
            raise ValueError("Client title must be 200 characters or fewer.")
        return cleaned if cleaned else None

    @field_validator("intro_message")
    @classmethod
    def normalize_intro_message(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) > 500:
            raise ValueError("Intro message must be 500 characters or fewer.")
        return cleaned if cleaned else None


class CreateClarificationLinkResponse(BaseModel):
    id: str
    analysis_id: str
    url: str
    client_title: str
    intro_message: Optional[str] = None
    created_at: str
    expires_at: str
    status: Literal["active"] = "active"


class ClarificationQuestionStatus(BaseModel):
    id: str
    text: str
    answered: bool = False
    pending_count: int = 0
    approved_count: int = 0
    rejected_count: int = 0


class ClarificationLinkStatusResponse(BaseModel):
    has_link: bool
    id: Optional[str] = None
    status: Literal["none", "active", "expired", "revoked"] = "none"
    client_title: Optional[str] = None
    intro_message: Optional[str] = None
    created_at: Optional[str] = None
    expires_at: Optional[str] = None
    revoked_at: Optional[str] = None
    total_answers: int = 0
    pending_answers: int = 0
    approved_answers: int = 0
    rejected_answers: int = 0
    question_statuses: list[ClarificationQuestionStatus] = Field(default_factory=list)


class RevokeClarificationLinkResponse(BaseModel):
    revoked: bool
    analysis_id: str


class PublicQuestionView(BaseModel):
    """Minimal public question view — strictly NO internal IDs, original text, or user data."""

    id: str
    text: str


class PublicClarifyViewResponse(BaseModel):
    """Strict minimal public response containing only client-facing title, intro, questions, and submission flag."""

    project_title: str
    intro_message: Optional[str] = None
    questions: list[PublicQuestionView]
    already_submitted: bool = False


class PublicAnswerItemInput(BaseModel):
    question_id: str = Field(..., min_length=1, max_length=64)
    answer_text: str = Field(..., min_length=1, max_length=2000)

    @field_validator("question_id")
    @classmethod
    def validate_question_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("question_id cannot be empty.")
        return cleaned

    @field_validator("answer_text")
    @classmethod
    def validate_answer_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Answer text cannot be empty.")
        if len(cleaned) > 2000:
            raise ValueError("Each answer must be 2000 characters or fewer.")
        return cleaned


class PublicSubmitAnswersRequest(BaseModel):
    answers: list[PublicAnswerItemInput] = Field(..., min_length=1, max_length=20)
    respondent_name: Optional[str] = Field(default=None, max_length=120)

    @field_validator("respondent_name")
    @classmethod
    def normalize_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None


class PublicSubmitAnswersResponse(BaseModel):
    submitted_count: int
    submitted_at: str
    message: str


class ClarificationAnswerRecord(BaseModel):
    id: str
    link_id: str
    analysis_id: str
    item_id: Optional[str] = None
    question_id: str
    question_text: str
    answer_text: str
    respondent_name: Optional[str] = None
    submitted_at: str
    status: Literal["pending", "approved", "rejected"]
    reviewed_at: Optional[str] = None


class ClarificationAnswerReviewResponse(BaseModel):
    answer: ClarificationAnswerRecord
    analysis: HistoryRecord
