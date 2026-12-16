"""Turns domain events into SNS notifications."""

import re
from typing import Any

from common.logger import get_logger
from common.timeutil import format_local
from models.registration import RegistrationStatus
from repositories.registration_repository import RegistrationRepository
from services import event_publisher as ev

logger = get_logger("notification_service")

_NON_ASCII = re.compile(r"[^\x20-\x7E]")


def _subject(text: str) -> str:
    return _NON_ASCII.sub("?", text).strip()[:100]


class NotificationService:
    def __init__(self, sns_client: Any, topic_arn: str, registrations: RegistrationRepository) -> None:
        self._sns = sns_client
        self._topic_arn = topic_arn
        self._registrations = registrations

    def send(
        self,
        *,
        kind: str,
        subject: str,
        body: str,
        event_id: str,
        user_id: str | None = None,
        email: str | None = None,
    ) -> None:
        attributes = {
            "notification_type": {"DataType": "String", "StringValue": kind},
            "event_id": {"DataType": "String", "StringValue": event_id},
        }
        if user_id:
            attributes["user_id"] = {"DataType": "String", "StringValue": user_id}
        if email:
            attributes["recipient_email"] = {"DataType": "String", "StringValue": email}
        self._sns.publish(
            TopicArn=self._topic_arn,
            Subject=_subject(subject),
            Message=body,
            MessageAttributes=attributes,
        )

    # -- message builders -------------------------------------------------------------------------

    @staticmethod
    def registration_confirmation(detail: dict[str, Any]) -> tuple[str, str]:
        when = format_local(detail["start_time"], detail["timezone"])
        return (
            f"Registration confirmed: {detail['title']}",
            f'Hi {detail["name"]},\n\nYour seat for "{detail["title"]}" is confirmed.\n'
            f"When: {when}\nEvent ID: {detail['event_id']}\n\nSee you there!",
        )

    @staticmethod
    def registration_cancellation(detail: dict[str, Any]) -> tuple[str, str]:
        return (
            f"Registration cancelled: {detail['title']}",
            f'Hi {detail["name"]},\n\nYour registration for "{detail["title"]}" has been cancelled '
            f"and your seat released.\nEvent ID: {detail['event_id']}",
        )

    @staticmethod
    def event_cancellation(detail: dict[str, Any], name: str) -> tuple[str, str]:
        when = format_local(detail["start_time"], detail["timezone"])
        return (
            f"Event cancelled: {detail['title']}",
            f'Hi {name},\n\nWe\'re sorry - "{detail["title"]}" scheduled for {when} has been cancelled.'
            f"\nEvent ID: {detail['event_id']}",
        )

    @staticmethod
    def reminder(event: dict[str, Any], name: str) -> tuple[str, str]:
        when = format_local(event["start_time"], event["timezone"])
        return (
            f"Reminder: {event['title']} is coming up",
            f'Hi {name},\n\nFriendly reminder that "{event["title"]}" starts {when}.\n'
            f"Event ID: {event['event_id']}",
        )

    # -- dispatch ---------------------------------------------------------------------------------

    def handle_domain_event(self, detail_type: str, detail: dict[str, Any]) -> int:
        """Send notifications for one EventBridge domain event; returns number of messages sent."""
        if detail_type == ev.USER_REGISTERED:
            subject, body = self.registration_confirmation(detail)
            self.send(
                kind="REGISTRATION_CONFIRMED",
                subject=subject,
                body=body,
                event_id=detail["event_id"],
                user_id=detail["user_id"],
                email=detail["email"],
            )
            return 1
        if detail_type == ev.REGISTRATION_CANCELED:
            subject, body = self.registration_cancellation(detail)
            self.send(
                kind="REGISTRATION_CANCELLED",
                subject=subject,
                body=body,
                event_id=detail["event_id"],
                user_id=detail["user_id"],
                email=detail["email"],
            )
            return 1
        if detail_type == ev.EVENT_CANCELED:
            sent = 0
            for registration in self._registrations.iter_for_event(
                detail["event_id"], status=RegistrationStatus.CONFIRMED
            ):
                subject, body = self.event_cancellation(detail, registration.name)
                self.send(
                    kind="EVENT_CANCELLED",
                    subject=subject,
                    body=body,
                    event_id=detail["event_id"],
                    user_id=registration.user_id,
                    email=registration.email,
                )
                sent += 1
            return sent
        logger.info("notification_ignored", extra={"detail_type": detail_type})
        return 0
