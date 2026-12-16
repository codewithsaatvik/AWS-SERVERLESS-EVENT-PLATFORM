"""Composition root: wires AWS clients -> repositories -> services (cached per warm container)."""

from functools import lru_cache

from common import aws
from common.config import get_settings
from repositories.event_repository import EventRepository
from repositories.registration_repository import RegistrationRepository
from services.event_publisher import EventPublisher
from services.event_service import EventService
from services.export_service import ExportService
from services.notification_service import NotificationService
from services.registration_service import RegistrationService
from services.reminder_service import ReminderService


@lru_cache
def event_repository() -> EventRepository:
    return EventRepository(aws.dynamodb_table())


@lru_cache
def registration_repository() -> RegistrationRepository:
    return RegistrationRepository(aws.dynamodb_table())


@lru_cache
def event_publisher() -> EventPublisher:
    settings = get_settings()
    return EventPublisher(aws.events_client(), settings.event_bus_name, settings.environment)


@lru_cache
def event_service() -> EventService:
    return EventService(event_repository(), event_publisher())


@lru_cache
def registration_service() -> RegistrationService:
    return RegistrationService(event_repository(), registration_repository(), event_publisher())


@lru_cache
def notification_service() -> NotificationService:
    return NotificationService(aws.sns_client(), get_settings().topic_arn, registration_repository())


@lru_cache
def reminder_service() -> ReminderService:
    return ReminderService(
        event_repository(),
        registration_repository(),
        notification_service(),
        get_settings().reminder_window_hours,
    )


@lru_cache
def export_service() -> ExportService:
    settings = get_settings()
    return ExportService(
        event_repository(),
        registration_repository(),
        aws.s3_client(),
        settings.export_bucket,
        settings.export_url_ttl_seconds,
    )


def clear_caches() -> None:
    """Reset every cached dependency (used by tests)."""
    for factory in (
        event_repository,
        registration_repository,
        event_publisher,
        event_service,
        registration_service,
        notification_service,
        reminder_service,
        export_service,
        get_settings,
    ):
        factory.cache_clear()
    aws.clear_clients()
