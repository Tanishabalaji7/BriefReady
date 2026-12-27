"""Per-user Analysis History CRUD, search, duplicate, and PDF export endpoints."""

from __future__ import annotations

import logging
import re
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict

from app.config import get_settings
from app.routes.auth import require_current_user
from app.schemas.auth import UserResponse
from app.schemas.history import (
    HistoryCreateRequest,
    HistoryCreateResponse,
    HistoryDuplicateResponse,
    HistoryRecord,
    HistorySummary,
    HistoryUpdateRequest,
)
from app.services.analysis_pipeline import run_analysis_pipeline
from app.services.history_store import (
    apply_verification_gap_action,
    build_export_payload_from_record,
    clear_all_analyses,
    create_analysis,
    delete_analysis,
    duplicate_analysis,
    get_analysis,
    list_analyses,
    update_analysis,
)
from app.services.pdf_exporter import generate_brief_pdf

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/history", tags=["history"])


def _safe_filename(title: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", title.strip()).strip("-")
    if not slug:
        slug = "Project-Brief"
    return f"BriefReady-{slug[:60]}.pdf"


@router.post("", response_model=HistoryCreateResponse, status_code=status.HTTP_201_CREATED)
def save_history(
    payload: HistoryCreateRequest,
    current_user: UserResponse = Depends(require_current_user),
) -> HistoryCreateResponse:
    """Save an analysis record for the logged-in user and return its id."""
    return create_analysis(payload, user_id=current_user.id)


@router.get("", response_model=list[HistorySummary], status_code=status.HTTP_200_OK)
def get_history_list(
    q: Optional[str] = Query(default=None, max_length=200, description="Case-insensitive search term"),
    current_user: UserResponse = Depends(require_current_user),
) -> list[HistorySummary]:
    """List the logged-in user's saved analyses newest first, optionally filtered by q."""
    return list_analyses(user_id=current_user.id, q=q)


@router.get("/{record_id}", response_model=HistoryRecord, status_code=status.HTTP_200_OK)
def get_history_record(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> HistoryRecord:
    """Fetch a single saved analysis owned by the logged-in user (404 otherwise)."""
    record = get_analysis(record_id, user_id=current_user.id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )
    return record


@router.put("/{record_id}", response_model=HistoryRecord, status_code=status.HTTP_200_OK)
def update_history_record(
    record_id: str,
    payload: HistoryUpdateRequest,
    current_user: UserResponse = Depends(require_current_user),
) -> HistoryRecord:
    """Update approvals_json, status, and updated_at on a record owned by the logged-in user."""
    updated = update_analysis(record_id, payload, user_id=current_user.id)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )
    return updated


@router.post(
    "/{record_id}/duplicate",
    response_model=HistoryDuplicateResponse,
    status_code=status.HTTP_201_CREATED,
)
def duplicate_history_record(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> HistoryDuplicateResponse:
    """Create a new copy with the same original_text only (no results, no approvals)."""
    duplicated = duplicate_analysis(record_id, user_id=current_user.id)
    if duplicated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )
    return duplicated


class VerificationGapActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["add", "dismiss"]


@router.post(
    "/{record_id}/reanalyze",
    response_model=HistoryRecord,
    status_code=status.HTTP_200_OK,
)
def reanalyze_history_record(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> HistoryRecord:
    """Re-run full two-stage analysis (first pass + second-pass verification) on a saved or duplicated record."""
    record = get_analysis(record_id, user_id=current_user.id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )

    settings = get_settings()
    analyzed = run_analysis_pipeline(record.original_text, settings, include_verification=True)
    result_dict = analyzed.model_dump()
    approvals_dict = {
        "confirmed_items": [
            {**item, "approved": False, "source_type": "original"}
            for item in result_dict["confirmed"]
        ],
        "unclear_items": result_dict["unclear"],
        "missing_items": result_dict["missing"],
        "questions": result_dict["questions"],
        "verification": result_dict.get("verification"),
        "project_title": record.title or "Client Project Brief",
        "summary_notes": "",
        "deliverables": [],
    }
    updated = update_analysis(
        record_id,
        HistoryUpdateRequest(
            result_json=result_dict,
            approvals_json=approvals_dict,
            status="in_review",
        ),
        user_id=current_user.id,
        version_source="initial",
        version_label="Re-analyzed (two-stage verification)",
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )
    return updated


@router.post(
    "/{record_id}/verification/gaps/{gap_id}",
    response_model=HistoryRecord,
    status_code=status.HTTP_200_OK,
)
def handle_verification_gap_action(
    record_id: str,
    gap_id: str,
    payload: VerificationGapActionRequest,
    current_user: UserResponse = Depends(require_current_user),
) -> HistoryRecord:
    """Add (as Unclear/Missing + question, never Confirmed) or dismiss a second-pass verification gap."""
    try:
        updated = apply_verification_gap_action(
            record_id,
            gap_id,
            payload.action,
            user_id=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )
    return updated


@router.get("/{record_id}/pdf", status_code=status.HTTP_200_OK)
def export_history_pdf(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> Response:
    """Generate a downloadable brief PDF from a saved analysis owned by the logged-in user."""
    record = get_analysis(record_id, user_id=current_user.id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )

    export_payload = build_export_payload_from_record(record)
    try:
        pdf_bytes = generate_brief_pdf(export_payload)
    except Exception as exc:
        logger.exception("History PDF export failed for %s: %s", record_id, type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate PDF from saved analysis.",
        ) from exc

    filename = _safe_filename(export_payload.project_title)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{record_id}", status_code=status.HTTP_200_OK)
def delete_history_record(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> dict[str, str | bool]:
    """Delete a single saved analysis owned by the logged-in user."""
    deleted = delete_analysis(record_id, user_id=current_user.id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved analysis not found.",
        )
    return {"deleted": True, "id": record_id}


@router.delete("", status_code=status.HTTP_200_OK)
def clear_history(
    current_user: UserResponse = Depends(require_current_user),
) -> dict[str, int]:
    """Clear all saved analyses belonging to the logged-in user."""
    deleted_count = clear_all_analyses(user_id=current_user.id)
    return {"deleted_count": deleted_count}
