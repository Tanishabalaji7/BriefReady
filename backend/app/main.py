"""FastAPI application entrypoint for BriefReady."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import configure_logging, get_settings
from app.routes.analyze import router as analyze_router
from app.routes.auth import router as auth_router
from app.routes.clarification import owner_clarify_router, public_clarify_router
from app.routes.export import router as export_router
from app.routes.health import root_health_router, router as health_router
from app.routes.history import router as history_router
from app.routes.quality import router as quality_router
from app.routes.scope_change import router as scope_change_router
from app.services.auth_store import init_demo_account
from app.services.database import init_db

logger = logging.getLogger(__name__)

_DEFAULT_FRONTEND_DIST = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"


def _resolve_frontend_dist() -> Path | None:
    custom = os.getenv("FRONTEND_DIST_DIR", "").strip()
    candidate = Path(custom) if custom else _DEFAULT_FRONTEND_DIST
    if candidate.is_dir() and (candidate / "index.html").is_file():
        return candidate
    return None


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title="BriefReady API",
        description="Evidence-backed client requirement analysis and project brief generation API.",
        version="2.0.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Accept"],
        expose_headers=["Content-Disposition"],
    )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        first_msg = errors[0].get("msg", "Invalid request payload.") if errors else "Invalid request payload."
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": first_msg,
                "errors": [
                    {
                        "loc": list(err.get("loc", [])),
                        "msg": err.get("msg", "Validation error"),
                    }
                    for err in errors
                ],
            },
        )

    db_backend = init_db()
    logger.info("Database: %s", db_backend)
    init_demo_account()
    app.include_router(root_health_router)
    app.include_router(health_router)
    app.include_router(analyze_router)
    app.include_router(export_router)
    app.include_router(history_router)
    app.include_router(scope_change_router)
    app.include_router(owner_clarify_router)
    app.include_router(public_clarify_router)
    app.include_router(quality_router)
    app.include_router(auth_router)

    frontend_dist = _resolve_frontend_dist()
    if frontend_dist is not None:
        assets_dir = frontend_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

        index_file = frontend_dist / "index.html"

        @app.get("/", include_in_schema=False)
        async def serve_spa_root() -> FileResponse:
            return FileResponse(index_file)

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str):
            if full_path.startswith("api/") or full_path == "api":
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="API endpoint not found.",
                )
            if full_path.startswith("c/") or full_path.startswith("reset-password/"):
                html = index_file.read_text(encoding="utf-8")
                meta_tags = []
                if 'name="robots"' not in html:
                    meta_tags.append('    <meta name="robots" content="noindex" />')
                if 'name="referrer"' not in html:
                    meta_tags.append('    <meta name="referrer" content="no-referrer" />')
                if meta_tags:
                    html = html.replace("</head>", "\n".join(meta_tags) + "\n  </head>", 1)
                return HTMLResponse(
                    content=html,
                    headers={
                        "X-Robots-Tag": "noindex, nofollow",
                        "Referrer-Policy": "no-referrer",
                        "Cache-Control": "no-store",
                    },
                )
            requested = (frontend_dist / full_path).resolve()
            if (
                requested.is_file()
                and frontend_dist.resolve() in requested.parents
            ):
                return FileResponse(requested)
            return FileResponse(index_file)

    return app


app = create_app()

