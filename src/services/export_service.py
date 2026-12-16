"""Attendee roster export to S3 (CSV or JSON, SSE-S3 encrypted)."""

import csv
import io
import json
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from common.exceptions import NotFoundError, ValidationError
from common.logger import get_logger
from common.timeutil import to_iso, utc_now
from models.registration import RegistrationStatus
from repositories.event_repository import EventRepository
from repositories.registration_repository import RegistrationRepository

logger = get_logger("export_service")

FORMATS = {"csv": "text/csv", "json": "application/json"}
COLUMNS = ["user_id", "name", "email", "status", "registered_at", "cancelled_at"]


def _safe_cell(value: Any) -> str:
    """Neutralise spreadsheet formula injection (=, +, -, @) in exported cells."""
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


class ExportService:
    def __init__(
        self,
        events: EventRepository,
        registrations: RegistrationRepository,
        s3_client: Any,
        bucket: str,
        url_ttl_seconds: int,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._events = events
        self._registrations = registrations
        self._s3 = s3_client
        self._bucket = bucket
        self._ttl = url_ttl_seconds
        self._clock = clock

    def export_roster(
        self, event_id: str, *, fmt: str = "csv", include_cancelled: bool = False
    ) -> dict[str, Any]:
        fmt = fmt.lower()
        if fmt not in FORMATS:
            raise ValidationError("format must be 'csv' or 'json'", details={"field": "format"})
        event = self._events.get(event_id)
        if event is None:
            raise NotFoundError("Event not found", details={"event_id": event_id})
        status = None if include_cancelled else RegistrationStatus.CONFIRMED
        rows = [r.to_api() for r in self._registrations.iter_for_event(event_id, status=status)]
        now = self._clock()
        body = self._render_csv(rows) if fmt == "csv" else self._render_json(event.to_api(), rows, now)
        key = f"rosters/{event_id}/{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}.{fmt}"
        self._s3.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=body.encode("utf-8"),
            ContentType=FORMATS[fmt],
            ServerSideEncryption="AES256",
        )
        url = self._s3.generate_presigned_url(
            "get_object", Params={"Bucket": self._bucket, "Key": key}, ExpiresIn=self._ttl
        )
        logger.info(
            "roster_exported",
            extra={"event_id": event_id, "bucket": self._bucket, "key": key, "rows": len(rows)},
        )
        return {
            "event_id": event_id,
            "bucket": self._bucket,
            "key": key,
            "format": fmt,
            "registrations": len(rows),
            "download_url": url,
            "expires_in_seconds": self._ttl,
        }

    @staticmethod
    def _render_csv(rows: list[dict[str, Any]]) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(COLUMNS)
        for row in rows:
            writer.writerow([_safe_cell(row.get(column)) for column in COLUMNS])
        return buffer.getvalue()

    @staticmethod
    def _render_json(event: dict[str, Any], rows: list[dict[str, Any]], now: datetime) -> str:
        return json.dumps(
            {"generated_at": to_iso(now), "event": event, "registrations": rows}, indent=2, default=str
        )
