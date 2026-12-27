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

from app.eval.run import MIN_INDEPENDENT_SAMPLES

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

    testset_size = int(data.get("testset_size", 0) or 0)
    datasets = data.get("datasets") if isinstance(data.get("datasets"), dict) else None
    heldout_ds = datasets.get("held_out") if datasets else None
    if "insufficient_evaluation_data" in data:
        insufficient = bool(data["insufficient_evaluation_data"])
    elif heldout_ds is not None:
        insufficient = int(heldout_ds.get("testset_size", 0) or 0) < MIN_INDEPENDENT_SAMPLES
    else:
        insufficient = testset_size == 0

    return {
        "source_file": latest.name,
        "run_date": data.get("run_date"),
        "model": data.get("model"),
        "mode": data.get("mode"),
        "dataset_type": data.get("dataset_type", "development"),
        "dataset_version": data.get("dataset_version"),
        "dataset_sha256": data.get("dataset_sha256"),
        "dataset_origin": data.get("dataset_origin", "hand_labelled_single_reviewer"),
        "review_status": data.get("review_status", "reviewed"),
        "prompt_version": data.get("prompt_version"),
        "rules_version": data.get("rules_version"),
        "insufficient_evaluation_data": insufficient,
        "min_independent_samples": data.get("min_independent_samples", MIN_INDEPENDENT_SAMPLES),
        "testset_size": testset_size,
        "matching_rule": data.get("matching_rule"),
        "category_counts": data.get("category_counts", {}),
        "domain_counts": data.get("domain_counts", {}),
        "summary": data.get("summary", {}),
        "pass_comparison": data.get("pass_comparison"),
        "per_category": data.get("per_category", {}),
        "fp_fn_breakdown": data.get("fp_fn_breakdown"),
        "datasets": datasets,
        "leakage_check": data.get("leakage_check"),
        "before_after": data.get("before_after"),
        "failures": data.get("failures", []),
        "limitations": data.get("limitations"),
    }
