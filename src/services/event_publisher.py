"""Publishes domain events to the custom EventBridge bus."""

from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from common.logger import get_logger
from common.serialization import dumps
from common.timeutil import now_iso
from models.event import Event
from models.registration import Registration

logger = get_logger("event_publisher")

EVENT_SOURCE = "eventplatform.events"
SCHEMA_VERSION = "1.0"

EVENT_CREATED = "EventCreated"
USER_REGISTERED = "UserRegistered"
REGISTRATION_CANCELED = "RegistrationCanceled"
EVENT_CANCELED = "EventCanceled"


class DomainEventPublisher(Protocol):
    def publish(self, detail_type: str, detail: dict[str, Any]) -> bool: ...


def event_detail(event: Event) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "title": event.title,
        "start_time": event.start_time,
        "end_time": event.end_time,
        "timezone": event.timezone,
        "capacity": event.capacity,
        "confirmed_count": event.confirmed_count,
        "status": event.status.value,
    }


def registration_detail(event: Event, registration: Registration) -> dict[str, Any]:
    return {
        **event_detail(event),
        "user_id": registration.user_id,
        "name": registration.name,
        "email": registration.email,
        "registered_at": registration.registered_at,
        "cancelled_at": registration.cancelled_at,
    }


class EventPublisher:
    def __init__(self, client: Any, bus_name: str, environment: str) -> None:
        self._client = client
        self._bus_name = bus_name
        self._environment = environment

    def publish(self, detail_type: str, detail: dict[str, Any]) -> bool:
        """Publish one event. Failures are logged, never raised: the DB write already committed.

        (For guaranteed delivery use a transactional outbox + DynamoDB Streams - see README.)
        """
        entry = {
            "EventBusName": self._bus_name,
            "Source": EVENT_SOURCE,
            "DetailType": detail_type,
            "Detail": dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "environment": self._environment,
                    "occurred_at": now_iso(),
                    **detail,
                }
            ),
        }
        try:
            response = self._client.put_events(Entries=[entry])
        except (ClientError, BotoCoreError):
            logger.exception("event_publish_failed", extra={"detail_type": detail_type})
            return False
        if response.get("FailedEntryCount"):
            logger.error("event_publish_rejected", extra={"detail_type": detail_type, "response": response})
            return False
        logger.info("event_published", extra={"detail_type": detail_type, "event_id": detail.get("event_id")})
        return True
