"""Opaque pagination tokens wrapping DynamoDB LastEvaluatedKey."""

import base64
import binascii
import json

from common.exceptions import ValidationError

DEFAULT_LIMIT = 25
MAX_LIMIT = 100


def encode_token(key: dict[str, str] | None) -> str | None:
    if not key:
        return None
    return base64.urlsafe_b64encode(json.dumps(key, separators=(",", ":")).encode()).decode()


def decode_token(token: str | None) -> dict[str, str] | None:
    if not token:
        return None
    try:
        key = json.loads(base64.urlsafe_b64decode(token.encode()))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise ValidationError("Invalid next_token", details={"field": "next_token"}) from exc
    if (
        not isinstance(key, dict)
        or not key
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in key.items())
    ):
        raise ValidationError("Invalid next_token", details={"field": "next_token"})
    return key


def parse_limit(raw: str | None, default: int = DEFAULT_LIMIT, maximum: int = MAX_LIMIT) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValidationError("limit must be an integer", details={"field": "limit"}) from exc
    if not 1 <= value <= maximum:
        raise ValidationError(f"limit must be between 1 and {maximum}", details={"field": "limit"})
    return value
