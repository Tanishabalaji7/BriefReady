"""Email one-time-code authentication routes (/api/auth/*)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.schemas.auth import (
    LogoutResponse,
    RequestCodePayload,
    RequestCodeResponse,
    UserResponse,
    VerifyCodePayload,
)
from app.services.auth_store import (
    SESSION_COOKIE_NAME,
    SESSION_DURATION_SECONDS,
    CodeVerificationError,
    RateLimitExceededError,
    create_session_token,
    request_login_code,
    verify_login_code,
    verify_session_token,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _is_localhost_request(request: Request) -> bool:
    host = (request.url.hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "testserver")


@router.post(
    "/request-code",
    response_model=RequestCodeResponse,
    status_code=status.HTTP_200_OK,
)
def post_request_code(payload: RequestCodePayload) -> RequestCodeResponse:
    """Generate and deliver a 6-digit login code without revealing whether the email exists."""
    try:
        request_login_code(payload.email)
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc

    return RequestCodeResponse(
        message="If this email is valid, a 6-digit login code has been sent."
    )


@router.post(
    "/verify",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
)
def post_verify_code(
    payload: VerifyCodePayload,
    request: Request,
    response: Response,
) -> UserResponse:
    """Verify OTP code, create user if new, and set a 7-day signed HttpOnly session cookie."""
    try:
        user = verify_login_code(payload.email, payload.code)
    except CodeVerificationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    token = create_session_token(user)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_DURATION_SECONDS,
        httponly=True,
        samesite="lax",
        secure=not _is_localhost_request(request),
        path="/",
    )
    return user


def require_current_user(request: Request) -> UserResponse:
    """FastAPI dependency returning the authenticated user or raising 401."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user = verify_session_token(token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated.",
        )
    return user


@router.get(
    "/me",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
)
def get_current_user(request: Request) -> UserResponse:
    """Return the authenticated user from the signed session cookie or 401."""
    return require_current_user(request)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
)
def post_logout(request: Request, response: Response) -> LogoutResponse:
    """Clear the session cookie."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=not _is_localhost_request(request),
    )
    return LogoutResponse(logged_out=True)
