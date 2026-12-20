"""POST /api/analyze endpoint."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status

from app.config import get_settings
from app.schemas.analysis import AnalyzeRequest, AnalyzeResponse
from app.services.analysis_pipeline import run_analysis_pipeline

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["analysis"])


@router.post("/analyze", response_model=AnalyzeResponse, status_code=status.HTTP_200_OK)
def analyze_request(payload: AnalyzeRequest) -> AnalyzeResponse:
    """Analyze a raw client request and return evidence-backed requirements."""
    settings = get_settings()
    if len(payload.text) > settings.max_input_length:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=(
                f"Client request exceeds the maximum allowed length of "
                f"{settings.max_input_length:,} characters."
            ),
        )

    logger.info("Analyzing client request (%d chars)", len(payload.text))
    result = run_analysis_pipeline(payload.text, settings)
    logger.info(
        "Analysis complete: mode=%s confirmed=%d unclear=%d missing=%d questions=%d dropped=%d",
        result.analysis_mode,
        len(result.confirmed),
        len(result.unclear),
        len(result.missing),
        len(result.questions),
        result.dropped_count,
    )
    return result

