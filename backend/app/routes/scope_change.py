"""Authenticated routes for Scope-Change Detection and Immutable Analysis Versions."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.config import get_settings
from app.routes.auth import _extract_client_ip, require_current_user
from app.schemas.auth import UserResponse
from app.schemas.scope_change import (
    AnalysisVersionRecord,
    AnalysisVersionSummary,
    ScopeApplyRequest,
    ScopeApplyResponse,
    ScopeCompareRequest,
    ScopeComparisonRecord,
    VersionDiffResponse,
)
from app.services.scope_change_store import (
    ScopeChangeNotFoundError,
    ScopeChangeRateLimitError,
    ScopeChangeValidationError,
    apply_comparison_decisions,
    compare_client_message,
    diff_versions,
    get_version,
    list_comparisons,
    list_versions,
)

router = APIRouter(prefix="/api/history", tags=["scope-changes"])


@router.post(
    "/{record_id}/compare",
    response_model=ScopeComparisonRecord,
    status_code=status.HTTP_201_CREATED,
)
def post_compare_client_message(
    record_id: str,
    payload: ScopeCompareRequest,
    request: Request,
    current_user: UserResponse = Depends(require_current_user),
) -> ScopeComparisonRecord:
    """Compare a follow-up client message against approved and open items."""
    settings = get_settings()
    client_ip = _extract_client_ip(request)
    try:
        return compare_client_message(
            analysis_id=record_id,
            user_id=current_user.id,
            message_text=payload.message_text,
            settings=settings,
            client_ip=client_ip,
        )
    except ScopeChangeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ScopeChangeRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except ScopeChangeValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.get(
    "/{record_id}/comparisons",
    response_model=list[ScopeComparisonRecord],
    status_code=status.HTTP_200_OK,
)
def get_scope_comparisons(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> list[ScopeComparisonRecord]:
    """List saved scope comparisons for this analysis (newest first)."""
    try:
        return list_comparisons(analysis_id=record_id, user_id=current_user.id)
    except ScopeChangeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/{record_id}/comparisons/{comparison_id}/apply",
    response_model=ScopeApplyResponse,
    status_code=status.HTTP_200_OK,
)
def post_apply_comparison_decisions(
    record_id: str,
    comparison_id: str,
    payload: ScopeApplyRequest,
    current_user: UserResponse = Depends(require_current_user),
) -> ScopeApplyResponse:
    """Apply explicit human decisions for scope-change findings and create a new version snapshot."""
    try:
        return apply_comparison_decisions(
            analysis_id=record_id,
            comparison_id=comparison_id,
            user_id=current_user.id,
            decisions=payload.decisions,
        )
    except ScopeChangeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ScopeChangeValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.get(
    "/{record_id}/versions",
    response_model=list[AnalysisVersionSummary],
    status_code=status.HTTP_200_OK,
)
def get_analysis_versions(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> list[AnalysisVersionSummary]:
    """List immutable version snapshots for this analysis (newest first)."""
    try:
        return list_versions(analysis_id=record_id, user_id=current_user.id)
    except ScopeChangeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# Registered BEFORE /{version_no} so FastAPI matches /versions/diff cleanly.
@router.get(
    "/{record_id}/versions/diff",
    response_model=VersionDiffResponse,
    status_code=status.HTTP_200_OK,
)
def get_analysis_versions_diff(
    record_id: str,
    from_alias: int | None = Query(None, alias="from", ge=1),
    to_alias: int | None = Query(None, alias="to", ge=1),
    from_version: int | None = Query(None, ge=1),
    to_version: int | None = Query(None, ge=1),
    current_user: UserResponse = Depends(require_current_user),
) -> VersionDiffResponse:
    """Return added, removed, and changed items between two immutable versions.

    Accepts `?from=a&to=b` (preferred) as well as `?from_version=a&to_version=b`.
    """
    resolved_from = from_alias if from_alias is not None else from_version
    resolved_to = to_alias if to_alias is not None else to_version
    if resolved_from is None or resolved_to is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Query parameters 'from' and 'to' (positive integers) are required.",
        )
    try:
        return diff_versions(
            analysis_id=record_id,
            from_version=resolved_from,
            to_version=resolved_to,
            user_id=current_user.id,
        )
    except ScopeChangeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/{record_id}/versions/{version_no}",
    response_model=AnalysisVersionRecord,
    status_code=status.HTTP_200_OK,
)
def get_analysis_version_detail(
    record_id: str,
    version_no: int,
    current_user: UserResponse = Depends(require_current_user),
) -> AnalysisVersionRecord:
    """Return a single read-only immutable version snapshot."""
    try:
        return get_version(
            analysis_id=record_id,
            version_no=version_no,
            user_id=current_user.id,
        )
    except ScopeChangeNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
