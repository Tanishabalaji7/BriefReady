"""Email + password authentication routes (/api/auth/*)."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.schemas.auth import (
    DemoInfoResponse,
    ForgotPasswordPayload,
    ForgotPasswordResponse,
    LoginPayload,
    LogoutResponse,
    RegisterPayload,
    ResetPasswordPayload,
    ResetPasswordResponse,
    ResetTokenStatusResponse,
    RestoreDemoResponse,
    UserResponse,
)
from app.services.auth_store import (
    SESSION_COOKIE_NAME,
    SESSION_DURATION_SECONDS,
    DemoAccountProtectedError,
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    InvalidResetTokenError,
    RateLimitExceededError,
    authenticate_user,
    complete_password_reset,
    create_session_token,
    get_demo_info,
    register_user,
    request_password_reset,
    restore_demo_data,
    validate_password_reset_token,
    verify_session_token,
)
from app.services.mailer import EmailDeliveryError

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _is_localhost_request(request: Request) -> bool:
    host = (request.url.hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "testserver")


def _extract_client_ip(request: Request) -> str:
    """Extract the real client IP behind a reverse proxy (X-Forwarded-For / X-Real-IP / client.host)."""
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        for part in forwarded.split(","):
            candidate = part.strip()
            if candidate:
                return candidate
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _set_session_cookie(response: Response, request: Request, user: UserResponse) -> None:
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


@router.post(
    "/demo/restore",
    response_model=RestoreDemoResponse,
    status_code=status.HTTP_200_OK,
)
def post_restore_demo_data(
    current_user: UserResponse = Depends(require_current_user),
) -> RestoreDemoResponse:
    """Delete and re-seed the shared demo account's 3 sample analyses (demo account only)."""
    if not current_user.is_demo:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restore demo data is only available for the shared reviewer demo account.",
        )
    count = restore_demo_data()
    return RestoreDemoResponse(restored=True, seeded_count=count)


@router.get(
    "/demo-info",
    response_model=DemoInfoResponse,
    status_code=status.HTTP_200_OK,
)
def get_demo_account_info() -> DemoInfoResponse:
    """Return examiner demo credentials if DEMO_EMAIL and DEMO_PASSWORD are configured."""
    return get_demo_info()


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def post_register(
    payload: RegisterPayload,
    request: Request,
    response: Response,
) -> UserResponse:
    """Create a new email+password account, set the signed session cookie, and return the user."""
    try:
        user = register_user(payload.email, payload.password)
    except EmailAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    _set_session_cookie(response, request, user)
    return user


@router.post(
    "/login",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
)
def post_login(
    payload: LoginPayload,
    request: Request,
    response: Response,
) -> UserResponse:
    """Authenticate email+password with rate limiting and set the signed session cookie."""
    client_ip = _extract_client_ip(request)
    try:
        user = authenticate_user(payload.email, payload.password, client_ip=client_ip)
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    _set_session_cookie(response, request, user)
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


def _resolve_reset_base_url(request: Request) -> str:
    configured = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    status_code=status.HTTP_200_OK,
)
def post_forgot_password(
    payload: ForgotPasswordPayload,
    request: Request,
) -> ForgotPasswordResponse:
    """Send a single-use password reset link to the specified email address."""
    client_ip = _extract_client_ip(request)
    base_url = _resolve_reset_base_url(request)
    try:
        message, delivery_mode = request_password_reset(
            payload.email,
            base_url=base_url,
            client_ip=client_ip,
        )
    except DemoAccountProtectedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except EmailDeliveryError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return ForgotPasswordResponse(message=message, delivery_mode=delivery_mode)


@router.get(
    "/reset-password/{token}",
    response_model=ResetTokenStatusResponse,
    status_code=status.HTTP_200_OK,
)
def get_reset_password_status(
    token: str,
    response: Response,
) -> ResetTokenStatusResponse:
    """Verify whether a password reset token is valid and return the masked email."""
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    try:
        masked_email = validate_password_reset_token(token)
    except InvalidResetTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=str(exc),
        ) from exc
    return ResetTokenStatusResponse(valid=True, masked_email=masked_email)


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    status_code=status.HTTP_200_OK,
)
def post_reset_password(
    payload: ResetPasswordPayload,
    response: Response,
) -> ResetPasswordResponse:
    """Replace the user's old password using a valid single-use reset token."""
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    try:
        complete_password_reset(payload.token, payload.new_password)
    except InvalidResetTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=str(exc),
        ) from exc
    return ResetPasswordResponse(
        message="Your password has been updated. You can now log in with your new password."
    )
