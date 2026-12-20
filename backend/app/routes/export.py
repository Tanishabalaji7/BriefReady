"""POST /api/export-pdf endpoint."""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, HTTPException, Response, status

from app.config import get_settings
from app.schemas.export import ExportPdfRequest
from app.services.pdf_exporter import generate_brief_pdf

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["export"])


def _safe_filename(project_title: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", project_title.strip()).strip("-")
    if not slug:
        slug = "Project-Brief"
    return f"BriefReady-{slug[:60]}.pdf"


@router.post("/export-pdf", status_code=status.HTTP_200_OK)
def export_brief_pdf(payload: ExportPdfRequest) -> Response:
    """Generate and return a downloadable A4 PDF project brief."""
    settings = get_settings()
    if len(payload.original_request) > settings.max_input_length:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=(
                f"Original request exceeds maximum export length of "
                f"{settings.max_input_length:,} characters."
            ),
        )

    try:
        pdf_bytes = generate_brief_pdf(payload)
    except Exception as exc:
        logger.exception("PDF export failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate PDF brief. Please check input content and try again.",
        ) from exc

    filename = _safe_filename(payload.project_title)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )

