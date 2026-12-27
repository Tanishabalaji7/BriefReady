"""Public (no-login) and owner (authenticated) routes for Client Clarification Links."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from app.routes.auth import _extract_client_ip, _is_localhost_request, require_current_user
from app.schemas.auth import UserResponse
from app.schemas.clarification import (
    ClarificationAnswerRecord,
    ClarificationAnswerReviewResponse,
    ClarificationLinkStatusResponse,
    CreateClarificationLinkRequest,
    CreateClarificationLinkResponse,
    PublicClarifyViewResponse,
    PublicSubmitAnswersRequest,
    PublicSubmitAnswersResponse,
    RevokeClarificationLinkResponse,
)
from app.services.clarification_store import (
    PUBLIC_LINK_UNAVAILABLE_MESSAGE,
    ClarificationNotFoundError,
    ClarificationValidationError,
    PublicLinkUnavailableError,
    PublicRateLimitError,
    create_clarification_link,
    get_clarification_link_status,
    get_public_clarify_view,
    list_clarification_answers,
    review_clarification_answer,
    revoke_clarification_link,
    submit_public_answers,
)

public_clarify_router = APIRouter(prefix="/api/public/clarify", tags=["public-clarify"])
owner_clarify_router = APIRouter(prefix="/api/history", tags=["clarification-links"])

PUBLIC_SECURITY_HEADERS: dict[str, str] = {
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
}


def _resolve_public_base_url(request: Request) -> str:
    """Resolve the public base URL from PUBLIC_BASE_URL; fall back to request URL ONLY in local dev."""
    configured = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured

    app_env = os.getenv("APP_ENV", os.getenv("ENV", "")).strip().lower()
    if _is_localhost_request(request) or app_env in ("dev", "development", "local"):
        return str(request.base_url).rstrip("/")

    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="PUBLIC_BASE_URL must be configured to generate clarification links.",
    )


def _apply_public_headers(response: Response) -> None:
    for header_name, header_val in PUBLIC_SECURITY_HEADERS.items():
        response.headers[header_name] = header_val


# --- PUBLIC ENDPOINTS (NO LOGIN) ---


@public_clarify_router.get(
    "/{token}",
    response_model=PublicClarifyViewResponse,
    status_code=status.HTTP_200_OK,
)
def get_public_clarification(
    token: str,
    response: Response,
) -> PublicClarifyViewResponse | JSONResponse:
    """Return ONLY client-facing title, optional intro, and snapshot questions for an active link."""
    _apply_public_headers(response)
    try:
        return get_public_clarify_view(token)
    except PublicLinkUnavailableError:
        return JSONResponse(
            status_code=status.HTTP_410_GONE,
            content={"detail": PUBLIC_LINK_UNAVAILABLE_MESSAGE},
            headers=PUBLIC_SECURITY_HEADERS,
        )


@public_clarify_router.post(
    "/{token}/answers",
    response_model=PublicSubmitAnswersResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_public_clarification_answers(
    token: str,
    payload: PublicSubmitAnswersRequest,
    request: Request,
    response: Response,
) -> PublicSubmitAnswersResponse | JSONResponse:
    """Submit answers to snapshot questions (rate-limited per real client IP & per token)."""
    _apply_public_headers(response)
    client_ip = _extract_client_ip(request)
    try:
        return submit_public_answers(token, payload, client_ip=client_ip)
    except PublicRateLimitError as exc:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": str(exc)},
            headers=PUBLIC_SECURITY_HEADERS,
        )
    except PublicLinkUnavailableError:
        return JSONResponse(
            status_code=status.HTTP_410_GONE,
            content={"detail": PUBLIC_LINK_UNAVAILABLE_MESSAGE},
            headers=PUBLIC_SECURITY_HEADERS,
        )
    except ClarificationValidationError as exc:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(exc)},
            headers=PUBLIC_SECURITY_HEADERS,
        )


# --- OWNER ENDPOINTS (LOGIN REQUIRED, FILTERED BY user_id) ---


@owner_clarify_router.post(
    "/{record_id}/clarification-link",
    response_model=CreateClarificationLinkResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_create_clarification_link(
    record_id: str,
    payload: CreateClarificationLinkRequest,
    request: Request,
    current_user: UserResponse = Depends(require_current_user),
) -> CreateClarificationLinkResponse:
    """Revoke any existing active link for this analysis, create a new one, and return the URL once."""
    base_url = _resolve_public_base_url(request)
    try:
        return create_clarification_link(
            analysis_id=record_id,
            user_id=current_user.id,
            expires_in_days=payload.expires_in_days,
            base_url=base_url,
            client_title=payload.client_title,
            intro_message=payload.intro_message,
        )
    except ClarificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ClarificationValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@owner_clarify_router.get(
    "/{record_id}/clarification-link",
    response_model=ClarificationLinkStatusResponse,
    status_code=status.HTTP_200_OK,
)
def get_owner_clarification_link_status(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> ClarificationLinkStatusResponse:
    """Return status, expiry, answer counts, and per-question answered markers (never raw token)."""
    try:
        return get_clarification_link_status(analysis_id=record_id, user_id=current_user.id)
    except ClarificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@owner_clarify_router.delete(
    "/{record_id}/clarification-link",
    response_model=RevokeClarificationLinkResponse,
    status_code=status.HTTP_200_OK,
)
def delete_owner_clarification_link(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> RevokeClarificationLinkResponse:
    """Revoke any active clarification link for this analysis."""
    try:
        revoked = revoke_clarification_link(analysis_id=record_id, user_id=current_user.id)
        return RevokeClarificationLinkResponse(revoked=revoked, analysis_id=record_id)
    except ClarificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@owner_clarify_router.get(
    "/{record_id}/answers",
    response_model=list[ClarificationAnswerRecord],
    status_code=status.HTTP_200_OK,
)
def get_owner_clarification_answers(
    record_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> list[ClarificationAnswerRecord]:
    """List submitted client clarification replies for this analysis."""
    try:
        return list_clarification_answers(analysis_id=record_id, user_id=current_user.id)
    except ClarificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@owner_clarify_router.post(
    "/{record_id}/answers/{answer_id}/approve",
    response_model=ClarificationAnswerReviewResponse,
    status_code=status.HTTP_200_OK,
)
def post_approve_clarification_answer(
    record_id: str,
    answer_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> ClarificationAnswerReviewResponse:
    """Approve a pending client reply and resolve all linked items into Confirmed."""
    try:
        return review_clarification_answer(
            analysis_id=record_id,
            answer_id=answer_id,
            user_id=current_user.id,
            decision="approved",
        )
    except ClarificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ClarificationValidationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@owner_clarify_router.post(
    "/{record_id}/answers/{answer_id}/reject",
    response_model=ClarificationAnswerReviewResponse,
    status_code=status.HTTP_200_OK,
)
def post_reject_clarification_answer(
    record_id: str,
    answer_id: str,
    current_user: UserResponse = Depends(require_current_user),
) -> ClarificationAnswerReviewResponse:
    """Reject a pending client reply without altering the requirement item."""
    try:
        return review_clarification_answer(
            analysis_id=record_id,
            answer_id=answer_id,
            user_id=current_user.id,
            decision="rejected",
        )
    except ClarificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ClarificationValidationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
