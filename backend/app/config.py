"""Application configuration loaded from environment variables."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

# Load backend/.env if present (never override explicit environment variables)
_BACKEND_DIR = Path(__file__).resolve().parent.parent
load_dotenv(_BACKEND_DIR / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_model: str
    gemini_timeout_seconds: float
    allowed_origins: list[str]
    max_input_length: int
    log_level: str

    @property
    def has_gemini_key(self) -> bool:
        key = self.gemini_api_key.strip()
        if not key:
            return False
        placeholder_prefixes = ("your_", "replace_", "example", "changeme")
        return not key.lower().startswith(placeholder_prefixes)


def get_settings() -> Settings:
    raw_origins = os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    )
    origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()]
    if not origins:
        origins = ["http://localhost:5173", "http://127.0.0.1:5173"]

    try:
        timeout_seconds = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "25"))
    except ValueError:
        timeout_seconds = 25.0

    try:
        max_input_length = int(os.getenv("MAX_INPUT_LENGTH", "50000"))
    except ValueError:
        max_input_length = 50000

    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
        gemini_timeout_seconds=max(3.0, timeout_seconds),
        allowed_origins=origins,
        max_input_length=max(1000, max_input_length),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )


def configure_logging(level_name: str = "INFO") -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

