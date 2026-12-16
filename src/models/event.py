"""Event entity plus validated create/update inputs."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from common.exceptions import ConflictError, ValidationError
from common.timeutil import parse_utc_iso, to_iso
from models import keys
from models.validators import parse_int, parse_string, parse_timezone, require_object

MAX_CAPACITY = 100_000


class EventStatus(StrEnum):
    SCHEDULED = "SCHEDULED"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    title: str
    description: str
    start_time: str
    end_time: str
    timezone: str
    capacity: int
    confirmed_count: int
    status: EventStatus
    created_at: str
    updated_at: str
    reminder_sent_at: str | None = None

    @property
    def remaining_seats(self) -> int:
        return max(self.capacity - self.confirmed_count, 0)

    def to_item(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            **keys.event_key(self.event_id),
            "entity_type": "EVENT",
            "event_id": self.event_id,
            "title": self.title,
            "description": self.description,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "timezone": self.timezone,
            "capacity": self.capacity,
            "confirmed_count": self.confirmed_count,
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "gsi1pk": keys.EVENTS_GSI_PK,
            "gsi1sk": keys.event_gsi1_sk(self.start_time, self.event_id),
        }
        if self.reminder_sent_at:
            item["reminder_sent_at"] = self.reminder_sent_at
        return item

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> "Event":
        return cls(
            event_id=item["event_id"],
            title=item["title"],
            description=item.get("description", ""),
            start_time=item["start_time"],
            end_time=item["end_time"],
            timezone=item["timezone"],
            capacity=int(item["capacity"]),
            confirmed_count=int(item["confirmed_count"]),
            status=EventStatus(item["status"]),
            created_at=item["created_at"],
            updated_at=item["updated_at"],
            reminder_sent_at=item.get("reminder_sent_at"),
        )

    def to_api(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "title": self.title,
            "description": self.description,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "timezone": self.timezone,
            "capacity": self.capacity,
            "confirmed_count": self.confirmed_count,
            "remaining_seats": self.remaining_seats,
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def validate_schedule(start: datetime, end: datetime) -> None:
    if end <= start:
        raise ValidationError(
            "end_time must be after start_time",
            details={"start_time": to_iso(start), "end_time": to_iso(end)},
        )


def _parse_title(value: Any) -> str:
    return parse_string(value, "title", max_length=200)


def _parse_description(value: Any) -> str:
    return parse_string(value, "description", min_length=0, max_length=2000)


def _parse_capacity(value: Any) -> int:
    return parse_int(value, "capacity", minimum=1, maximum=MAX_CAPACITY)


@dataclass(frozen=True, slots=True)
class EventCreate:
    title: str
    description: str
    start_time: str
    end_time: str
    timezone: str
    capacity: int

    @classmethod
    def from_payload(cls, payload: Any, *, now: datetime) -> "EventCreate":
        body = require_object(payload)
        allowed = {"title", "description", "start_time", "end_time", "timezone", "capacity", "status"}
        unknown = sorted(set(body) - allowed)
        if unknown:
            raise ValidationError(f"Unknown fields: {', '.join(unknown)}", details={"fields": unknown})
        missing = [f for f in ("title", "start_time", "end_time", "capacity") if f not in body]
        if missing:
            raise ValidationError(
                f"Missing required fields: {', '.join(missing)}", details={"fields": missing}
            )
        status = body.get("status", EventStatus.SCHEDULED.value)
        if status != EventStatus.SCHEDULED.value:
            raise ValidationError("New events must have status SCHEDULED", details={"field": "status"})
        start = parse_utc_iso(body["start_time"], "start_time")
        end = parse_utc_iso(body["end_time"], "end_time")
        validate_schedule(start, end)
        if start <= now:
            raise ValidationError("start_time must be in the future", details={"field": "start_time"})
        return cls(
            title=_parse_title(body["title"]),
            description=_parse_description(body.get("description", "")),
            start_time=to_iso(start),
            end_time=to_iso(end),
            timezone=parse_timezone(body.get("timezone", "UTC")),
            capacity=_parse_capacity(body["capacity"]),
        )


@dataclass(frozen=True, slots=True)
class EventUpdate:
    """Validated partial update (status transitions are handled separately by the service)."""

    changes: dict[str, Any]

    ALLOWED = ("title", "description", "start_time", "end_time", "timezone", "capacity")

    @classmethod
    def from_payload(cls, payload: Any) -> "EventUpdate":
        body = require_object(payload)
        unknown = sorted(set(body) - set(cls.ALLOWED))
        if unknown:
            raise ValidationError(
                f"Unknown or immutable fields: {', '.join(unknown)}", details={"fields": unknown}
            )
        if not body:
            raise ValidationError(
                "Provide at least one field to update", details={"allowed": list(cls.ALLOWED)}
            )
        changes: dict[str, Any] = {}
        if "title" in body:
            changes["title"] = _parse_title(body["title"])
        if "description" in body:
            changes["description"] = _parse_description(body["description"])
        if "timezone" in body:
            changes["timezone"] = parse_timezone(body["timezone"])
        if "capacity" in body:
            changes["capacity"] = _parse_capacity(body["capacity"])
        if "start_time" in body:
            changes["start_time"] = to_iso(parse_utc_iso(body["start_time"], "start_time"))
        if "end_time" in body:
            changes["end_time"] = to_iso(parse_utc_iso(body["end_time"], "end_time"))
        return cls(changes=changes)

    def validate_against(self, event: Event, now: datetime) -> None:
        start_iso = self.changes.get("start_time", event.start_time)
        end_iso = self.changes.get("end_time", event.end_time)
        validate_schedule(parse_utc_iso(start_iso), parse_utc_iso(end_iso))
        if "start_time" in self.changes and parse_utc_iso(start_iso) <= now:
            raise ValidationError("start_time must be in the future", details={"field": "start_time"})
        new_capacity = self.changes.get("capacity")
        if new_capacity is not None and new_capacity < event.confirmed_count:
            raise ConflictError(
                f"capacity ({new_capacity}) cannot be lower than confirmed registrations "
                f"({event.confirmed_count}); cancel registrations first",
                details={"confirmed_count": event.confirmed_count, "requested_capacity": new_capacity},
            )
