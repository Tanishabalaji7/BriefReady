"""Strict Pydantic schemas for email + password authentication."""

from __future__ import annotations

import re
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
)

PASSWORD_MIN_CHARS = 8
PASSWORD_MAX_BYTES = 72


def _normalize_and_validate_email(value: str) -> str:
    cleaned = value.strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def _validate_password_bounds(value: str) -> str:
    if len(value) < PASSWORD_MIN_CHARS:
        raise ValueError("Password must be at least 8 characters long.")
    if len(value.encode("utf-8")) > PASSWORD_MAX_BYTES:
        raise ValueError("Password cannot exceed 72 bytes.")
    return value


class RegisterPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(...)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return _validate_password_bounds(value)


class LoginPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)

    @field_validator("password")
    @classmethod
    def validate_password_max_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > PASSWORD_MAX_BYTES:
            raise ValueError("Password cannot exceed 72 bytes.")
        return value


class UserResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    email: str
    created_at: str
    is_demo: bool = False


class RestoreDemoResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restored: bool = True
    seeded_count: int = 3


class LogoutResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logged_out: bool = True


class DemoInfoResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    email: Optional[str] = None
    password: Optional[str] = None


class ForgotPasswordPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_and_validate_email(value)


class ForgotPasswordResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str
    delivery_mode: str = "console"


class ResetTokenStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    valid: bool = True
    masked_email: str


class ResetPasswordPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=16, max_length=256)
    new_password: str = Field(...)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return _validate_password_bounds(value)


class ResetPasswordResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str
