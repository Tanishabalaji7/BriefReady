"""Email + password authentication routes (/api/auth/*)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.schemas.auth import (
    DemoInfoResponse,
    LoginPayload,
    LogoutResponse,
    RegisterPayload,
    UserResponse,
)
from app.services.auth_store import (
    SESSION_COOKIE_NAME,
    SESSION_DURATION_SECONDS,
    EmailAlreadyExistsError,
    InvalidCredentialsError,
    RateLimitExceededError,
    authenticate_user,
    create_session_token,
    get_demo_info,
    register_user,
    verify_session_token,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _is_localhost_request(request: Request) -> bool:
    host = (request.url.hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "testserver")


def _extract_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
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
