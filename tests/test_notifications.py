"""EventBridge -> SNS notification handler."""

import pytest

from handlers import notifications as handler


def _bridge_event(detail_type, detail):
    return {
        "version": "0",
        "source": "eventplatform.events",
        "detail-type": detail_type,
        "detail": detail,
    }


def test_user_registered_and_cancellation_messages(aws, lambda_context):
    detail = {
        "event_id": "evt-1",
        "title": "Café Night – Δ",
        "start_time": "2026-12-20T10:00:00Z",
        "timezone": "Asia/Kolkata",
        "user_id": "u1",
        "name": "Asha",
        "email": "asha@example.com",
    }
    assert (
        handler.process_domain_event(_bridge_event("UserRegistered", detail), lambda_context)[
            "notifications_sent"
        ]
        == 1
    )
    assert (
        handler.process_domain_event(_bridge_event("RegistrationCanceled", detail), lambda_context)[
            "notifications_sent"
        ]
        == 1
    )

    confirmed, cancelled = aws.drain_notifications()
    assert confirmed["attributes"]["notification_type"] == "REGISTRATION_CONFIRMED"
    assert confirmed["attributes"]["recipient_email"] == "asha@example.com"
    assert "15:30 IST" in confirmed["Message"] and "Hi Asha" in confirmed["Message"]
    assert confirmed["Subject"].isascii()  # SNS subjects must be ASCII
    assert cancelled["attributes"]["notification_type"] == "REGISTRATION_CANCELLED"


def test_event_cancelled_fans_out_to_confirmed_registrants_only(
    aws, lambda_context, event_service, registration_service, event_payload, user_payload, publisher
):
    event = event_service.create_event(event_payload(capacity=5))
    for n in (1, 2, 3):
        registration_service.register(event.event_id, user_payload(n))
    registration_service.cancel_registration(event.event_id, "user-3")
    event_service.cancel_event(event.event_id)
    detail = next(d for t, d in publisher.events if t == "EventCanceled")

    result = handler.process_domain_event(_bridge_event("EventCanceled", detail), lambda_context)

    assert result["notifications_sent"] == 2
    messages = aws.drain_notifications()
    assert {m["attributes"]["user_id"] for m in messages} == {"user-1", "user-2"}
    assert all("cancelled" in m["Subject"].lower() for m in messages)


def test_unknown_detail_type_is_ignored(aws, lambda_context):
    assert (
        handler.process_domain_event(_bridge_event("EventCreated", {"event_id": "e"}), lambda_context)[
            "notifications_sent"
        ]
        == 0
    )


def test_failures_are_reraised_so_eventbridge_can_retry(aws, lambda_context):
    with pytest.raises(KeyError):
        handler.process_domain_event(_bridge_event("UserRegistered", {"event_id": "e"}), lambda_context)
