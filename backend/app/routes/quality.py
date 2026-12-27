"""Public (no-login) Measured Quality Report endpoint.

Reads the latest saved evaluation report from eval/results/ stored in the repo.
NEVER calls Gemini and requires no authentication.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Response, status

router = APIRouter(prefix="/api/public", tags=["public-quality"])


def _resolve_results_dir() -> Path:
    custom = os.getenv("EVAL_RESULTS_DIR", "").strip()
    if custom:
        return Path(custom)
    # backend/app/routes/quality.py -> repo root is parents[3]
    return Path(__file__).resolve().parents[3] / "eval" / "results"


def _pick_latest_results_file(results_dir: Path) -> Path | None:
    if not results_dir.is_dir():
        return None
    json_files = sorted(
        (p for p in results_dir.iterdir() if p.is_file() and p.suffix == ".json"),
        key=lambda p: p.name,
    )
    if not json_files:
        return None
    # Prefer timestamped/final result files over temporary baseline_before.json if both exist
    non_baseline = [p for p in json_files if not p.name.startswith("baseline_")]
    candidates = non_baseline if non_baseline else json_files
    return candidates[-1]


@router.get("/quality", status_code=status.HTTP_200_OK)
def get_public_quality_report(response: Response) -> dict[str, Any]:
    """Return the latest measured evaluation summary (no login, never invokes Gemini)."""
    response.headers["Cache-Control"] = "no-cache"
    results_dir = _resolve_results_dir()
    latest = _pick_latest_results_file(results_dir)
    if latest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No evaluation results file found yet.",
        )

    try:
        data = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Saved evaluation report could not be parsed.",
        ) from exc

    if not isinstance(data, dict):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Saved evaluation report has an invalid format.",
        )

    return {
        "source_file": latest.name,
        "run_date": data.get("run_date"),
        "model": data.get("model"),
        "mode": data.get("mode"),
        "testset_size": data.get("testset_size", 0),
        "matching_rule": data.get("matching_rule"),
        "category_counts": data.get("category_counts", {}),
        "summary": data.get("summary", {}),
        "before_after": data.get("before_after"),
        "failures": data.get("failures", []),
        "limitations": data.get("limitations"),
    }
