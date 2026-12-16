"""UTC / ISO-8601 helpers. All timestamps are stored as 'YYYY-MM-DDTHH:MM:SSZ' (sortable strings)."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from common.exceptions import ValidationError

ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def to_iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime(ISO_FORMAT)


def now_iso() -> str:
    return to_iso(utc_now())


def parse_utc_iso(value: object, field: str = "timestamp") -> datetime:
    """Parse an ISO-8601 string that must be expressed in UTC (``Z`` or ``+00:00``)."""
    message = f"{field} must be an ISO-8601 UTC timestamp, e.g. 2026-12-20T10:00:00Z"
    if not isinstance(value, str):
        raise ValidationError(message, details={"field": field})
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(message, details={"field": field}) from exc
    offset = parsed.utcoffset()
    if parsed.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise ValidationError(message, details={"field": field})
    return parsed.astimezone(UTC).replace(microsecond=0)


def format_local(iso_value: str, tz_name: str) -> str:
    """Human friendly local time for notifications, e.g. 'Sat 20 Dec 2026, 15:30 IST'."""
    local = datetime.strptime(iso_value, ISO_FORMAT).replace(tzinfo=UTC).astimezone(ZoneInfo(tz_name))
    return f"{local.strftime('%a %d %b %Y, %H:%M')} {local.tzname()} ({iso_value})"
