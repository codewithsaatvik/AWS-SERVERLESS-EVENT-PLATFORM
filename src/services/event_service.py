"""Business logic for scheduling events."""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any

from common.exceptions import ConflictError, NotFoundError, ValidationError
from common.logger import get_logger
from common.timeutil import parse_utc_iso, to_iso, utc_now
from models.event import Event, EventCreate, EventStatus, EventUpdate
from models.validators import require_object
from repositories.base import Page
from repositories.event_repository import EventRepository
from services import event_publisher as ev
from services.event_publisher import DomainEventPublisher, event_detail

logger = get_logger("event_service")


class EventService:
    def __init__(
        self,
        events: EventRepository,
        publisher: DomainEventPublisher,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._events = events
        self._publisher = publisher
        self._clock = clock

    def create_event(self, payload: Any) -> Event:
        now = self._clock()
        data = EventCreate.from_payload(payload, now=now)
        event = Event(
            event_id=str(uuid.uuid4()),
            title=data.title,
            description=data.description,
            start_time=data.start_time,
            end_time=data.end_time,
            timezone=data.timezone,
            capacity=data.capacity,
            confirmed_count=0,
            status=EventStatus.SCHEDULED,
            created_at=to_iso(now),
            updated_at=to_iso(now),
        )
        self._events.create(event)
        self._publisher.publish(ev.EVENT_CREATED, event_detail(event))
        logger.info("event_created", extra={"event_id": event.event_id})
        return event

    def get_event(self, event_id: str) -> Event:
        event = self._events.get(event_id)
        if event is None:
            raise NotFoundError("Event not found", details={"event_id": event_id})
        return event

    def list_events(
        self,
        *,
        status: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        limit: int = 25,
        start_key: dict[str, str] | None = None,
    ) -> Page[Event]:
        """Upcoming events (default: SCHEDULED, starting from now). ``status='ALL'`` disables the filter."""
        if status is None:
            status_filter: EventStatus | None = EventStatus.SCHEDULED
        elif status.upper() == "ALL":
            status_filter = None
        else:
            try:
                status_filter = EventStatus(status.upper())
            except ValueError as exc:
                raise ValidationError(
                    "status must be SCHEDULED, CANCELLED, COMPLETED or ALL", details={"field": "status"}
                ) from exc
        start = to_iso(parse_utc_iso(from_time, "from")) if from_time else to_iso(self._clock())
        end = to_iso(parse_utc_iso(to_time, "to")) if to_time else None
        if end and end < start:
            raise ValidationError("'to' must not be earlier than 'from'")
        return self._events.query_by_start(
            from_time=start, to_time=end, status=status_filter, limit=limit, start_key=start_key
        )

    def update_event(self, event_id: str, payload: Any) -> Event:
        body = require_object(payload)
        if "status" in body:
            if len(body) > 1:
                raise ValidationError("Status changes must be sent on their own", details={"field": "status"})
            return self._change_status(event_id, body["status"])
        update = EventUpdate.from_payload(body)
        now = self._clock()
        event = self.get_event(event_id)
        self._assert_scheduled(event)
        update.validate_against(event, now)
        remove = ("reminder_sent_at",) if "start_time" in update.changes else ()
        updated = self._events.update_details(event_id, update.changes, now_iso=to_iso(now), remove=remove)
        logger.info("event_updated", extra={"event_id": event_id, "fields": sorted(update.changes)})
        return updated

    def cancel_event(self, event_id: str) -> Event:
        event = self.get_event(event_id)
        self._assert_scheduled(event)
        cancelled = self._events.set_status(
            event_id, EventStatus.CANCELLED, expected=EventStatus.SCHEDULED, now_iso=to_iso(self._clock())
        )
        self._publisher.publish(ev.EVENT_CANCELED, event_detail(cancelled))
        logger.info("event_cancelled", extra={"event_id": event_id})
        return cancelled

    def _change_status(self, event_id: str, raw_status: Any) -> Event:
        if raw_status == EventStatus.CANCELLED.value:
            return self.cancel_event(event_id)
        if raw_status != EventStatus.COMPLETED.value:
            raise ValidationError(
                "status can only be changed to CANCELLED or COMPLETED", details={"field": "status"}
            )
        now = self._clock()
        event = self.get_event(event_id)
        self._assert_scheduled(event)
        if parse_utc_iso(event.start_time) > now:
            raise ConflictError("An event cannot be completed before it has started")
        return self._events.set_status(
            event_id, EventStatus.COMPLETED, expected=EventStatus.SCHEDULED, now_iso=to_iso(now)
        )

    @staticmethod
    def _assert_scheduled(event: Event) -> None:
        if event.status != EventStatus.SCHEDULED:
            raise ConflictError(
                f"Event is {event.status.value} and can no longer be modified",
                details={"status": event.status.value},
            )
