"""Business logic for seat registrations."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from common.exceptions import (
    ConflictError,
    DuplicateRegistrationError,
    EventFullError,
    EventNotOpenError,
    NotFoundError,
    ValidationError,
)
from common.logger import get_logger
from common.timeutil import parse_utc_iso, to_iso, utc_now
from models.event import Event, EventStatus
from models.registration import Registration, RegistrationCreate, RegistrationStatus
from models.validators import parse_user_id
from repositories.base import Page
from repositories.event_repository import EventRepository
from repositories.registration_repository import RegistrationRepository, SeatNotAvailableError
from services import event_publisher as ev
from services.event_publisher import DomainEventPublisher, registration_detail

logger = get_logger("registration_service")


def parse_registration_status(raw: str | None) -> RegistrationStatus | None:
    if raw is None or raw.upper() == "ALL":
        return None
    try:
        return RegistrationStatus(raw.upper())
    except ValueError as exc:
        raise ValidationError(
            "status must be CONFIRMED, CANCELLED or ALL", details={"field": "status"}
        ) from exc


class RegistrationService:
    def __init__(
        self,
        events: EventRepository,
        registrations: RegistrationRepository,
        publisher: DomainEventPublisher,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._events = events
        self._registrations = registrations
        self._publisher = publisher
        self._clock = clock

    def register(self, event_id: str, payload: Any) -> Registration:
        now = self._clock()
        data = RegistrationCreate.from_payload(payload)
        event = self._require_event(event_id)
        # Fast, friendly pre-checks (the conditional transaction below is authoritative).
        self._assert_open(event, now, check_capacity=False)
        existing = self._registrations.get(event_id, data.user_id)
        if existing is not None and existing.status == RegistrationStatus.CONFIRMED:
            raise DuplicateRegistrationError(
                "User already has an active registration for this event",
                details={"event_id": event_id, "user_id": data.user_id},
            )
        self._assert_open(event, now)
        registration = Registration(
            event_id=event_id,
            user_id=data.user_id,
            name=data.name,
            email=data.email,
            status=RegistrationStatus.CONFIRMED,
            registered_at=to_iso(now),
        )
        try:
            self._registrations.register(event, registration, now_iso=to_iso(now))
        except SeatNotAvailableError:
            # Lost a race (or the snapshot was stale): re-read to report the precise reason.
            self._assert_open(self._require_event(event_id), now)
            raise EventFullError("Event is full", details={"event_id": event_id}) from None
        self._publisher.publish(ev.USER_REGISTERED, registration_detail(event, registration))
        logger.info("user_registered", extra={"event_id": event_id, "user_id": data.user_id})
        return registration

    def cancel_registration(self, event_id: str, user_id: str) -> Registration:
        now = self._clock()
        parse_user_id(user_id)
        event = self._require_event(event_id)
        registration = self._registrations.get(event_id, user_id)
        if registration is None:
            raise NotFoundError("Registration not found", details={"event_id": event_id, "user_id": user_id})
        if registration.status != RegistrationStatus.CONFIRMED:
            raise ConflictError("Registration is already cancelled")
        self._registrations.cancel(event_id, user_id, now_iso=to_iso(now))
        cancelled = Registration(
            event_id=registration.event_id,
            user_id=registration.user_id,
            name=registration.name,
            email=registration.email,
            status=RegistrationStatus.CANCELLED,
            registered_at=registration.registered_at,
            cancelled_at=to_iso(now),
        )
        self._publisher.publish(ev.REGISTRATION_CANCELED, registration_detail(event, cancelled))
        logger.info("registration_cancelled", extra={"event_id": event_id, "user_id": user_id})
        return cancelled

    def list_for_event(
        self,
        event_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
        start_key: dict[str, str] | None = None,
    ) -> Page[Registration]:
        self._require_event(event_id)
        return self._registrations.query_for_event(
            event_id, status=parse_registration_status(status), limit=limit, start_key=start_key
        )

    def list_for_user(self, user_id: str, *, status: str | None = None) -> list[tuple[Registration, Event]]:
        parse_user_id(user_id)
        registrations = self._registrations.list_for_user(user_id, status=parse_registration_status(status))
        events = self._events.batch_get([r.event_id for r in registrations])
        pairs = [(r, events[r.event_id]) for r in registrations if r.event_id in events]
        return sorted(pairs, key=lambda pair: (pair[1].start_time, pair[1].event_id))

    def _require_event(self, event_id: str) -> Event:
        event = self._events.get(event_id)
        if event is None:
            raise NotFoundError("Event not found", details={"event_id": event_id})
        return event

    @staticmethod
    def _assert_open(event: Event, now: datetime, *, check_capacity: bool = True) -> None:
        if event.status != EventStatus.SCHEDULED:
            raise EventNotOpenError(f"Event is {event.status.value}; registration is closed")
        if parse_utc_iso(event.start_time) <= now:
            raise EventNotOpenError("Event has already started; registration is closed")
        if check_capacity and event.confirmed_count >= event.capacity:
            raise EventFullError("Event is full", details={"event_id": event.event_id})
