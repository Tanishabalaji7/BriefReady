"""Health check endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from app.config import get_settings

router = APIRouter(prefix="/api", tags=["health"])
root_health_router = APIRouter(tags=["health"])


@root_health_router.get("/healthz")
def healthz() -> dict[str, str]:
    """Lightweight liveness check returning 200 without touching the database."""
    return {"status": "ok"}


@router.get("/health")
def health_check() -> dict[str, str | bool]:
    settings = get_settings()
    return {
        "status": "ok",
        "service": "BriefReady API",
        "gemini_configured": settings.has_gemini_key,
    }

