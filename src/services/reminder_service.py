"""Finds events starting soon and sends one reminder per confirmed registrant."""

from datetime import datetime, timedelta
from typing import Any

from common.logger import get_logger
from common.timeutil import to_iso
from models.event import EventStatus
from models.registration import RegistrationStatus
from repositories.event_repository import EventRepository
from repositories.registration_repository import RegistrationRepository
from services.notification_service import NotificationService

logger = get_logger("reminder_service")


class ReminderService:
    def __init__(
        self,
        events: EventRepository,
        registrations: RegistrationRepository,
        notifications: NotificationService,
        window_hours: int,
    ) -> None:
        self._events = events
        self._registrations = registrations
        self._notifications = notifications
        self._window = timedelta(hours=window_hours)

    def send_due_reminders(self, now: datetime) -> dict[str, int]:
        """Idempotent: an event is *claimed* (conditional write) before messages go out,
        so overlapping schedule runs cannot double-send. If publishing fails the claim is
        released and the next run retries (at-least-once delivery)."""
        now_iso = to_iso(now)
        summary = {"events_checked": 0, "events_reminded": 0, "reminders_sent": 0, "failures": 0}
        for event in self._events.iter_by_start(
            from_time=now_iso, to_time=to_iso(now + self._window), status=EventStatus.SCHEDULED
        ):
            summary["events_checked"] += 1
            if event.reminder_sent_at or not self._events.claim_reminder(event.event_id, now_iso):
                continue
            payload: dict[str, Any] = {
                "event_id": event.event_id,
                "title": event.title,
                "start_time": event.start_time,
                "timezone": event.timezone,
            }
            try:
                for registration in self._registrations.iter_for_event(
                    event.event_id, status=RegistrationStatus.CONFIRMED
                ):
                    subject, body = self._notifications.reminder(payload, registration.name)
                    self._notifications.send(
                        kind="EVENT_REMINDER",
                        subject=subject,
                        body=body,
                        event_id=event.event_id,
                        user_id=registration.user_id,
                        email=registration.email,
                    )
                    summary["reminders_sent"] += 1
                summary["events_reminded"] += 1
            except Exception:
                logger.exception("reminder_failed", extra={"event_id": event.event_id})
                self._events.release_reminder(event.event_id)
                summary["failures"] += 1
        logger.info("reminders_complete", extra=summary)
        return summary
