"""Small, dependency-free input validators raising ValidationError (HTTP 400)."""

import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from common.exceptions import ValidationError

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USER_ID_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")


def require_object(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValidationError("Request body must be a JSON object")
    return payload


def parse_string(value: Any, field: str, *, min_length: int = 1, max_length: int = 255) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string", details={"field": field})
    cleaned = value.strip()
    if not min_length <= len(cleaned) <= max_length:
        raise ValidationError(
            f"{field} must be between {min_length} and {max_length} characters", details={"field": field}
        )
    return cleaned


def parse_int(value: Any, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be an integer", details={"field": field})
    if not minimum <= value <= maximum:
        raise ValidationError(f"{field} must be between {minimum} and {maximum}", details={"field": field})
    return value


def parse_timezone(value: Any, field: str = "timezone") -> str:
    name = parse_string(value, field, max_length=64)
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValidationError(
            f"{field} must be a valid IANA timezone, e.g. Asia/Kolkata", details={"field": field}
        ) from exc
    return name


def parse_email(value: Any, field: str = "email") -> str:
    email = parse_string(value, field, max_length=254).lower()
    if not EMAIL_RE.match(email):
        raise ValidationError(f"{field} must be a valid email address", details={"field": field})
    return email


def parse_user_id(value: Any, field: str = "user_id") -> str:
    if not isinstance(value, str) or not USER_ID_RE.match(value):
        raise ValidationError(
            f"{field} must be 1-128 characters of letters, digits, '_', '.', '@' or '-'",
            details={"field": field},
        )
    return value
