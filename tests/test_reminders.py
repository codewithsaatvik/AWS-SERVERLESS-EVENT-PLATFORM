"""Reminder workflow: window selection, idempotency, per-registrant fan-out."""

from datetime import timedelta

from common.timeutil import to_iso
from handlers import dependencies as deps
from handlers import reminders as reminder_handler
from services.notification_service import NotificationService
from services.reminder_service import ReminderService
from tests.conftest import NOW


def _service(aws, events_repo, regs_repo, hours=24):
    notifications = NotificationService(aws.sns, aws.topic_arn, regs_repo)
    return ReminderService(events_repo, regs_repo, notifications, hours)


def _event(event_service, event_payload, hours_from_now, title, capacity=5):
    start = NOW + timedelta(hours=hours_from_now)
    return event_service.create_event(
        event_payload(
            title=title,
            capacity=capacity,
            start_time=to_iso(start),
            end_time=to_iso(start + timedelta(hours=1)),
        )
    )


def test_reminders_sent_once_to_confirmed_registrants_inside_window(
    aws, events_repo, regs_repo, event_service, registration_service, event_payload, user_payload
):
    soon = _event(event_service, event_payload, 5, "Soon")
    later = _event(event_service, event_payload, 72, "Much later")
    cancelled = _event(event_service, event_payload, 6, "Cancelled")
    for event in (soon, later, cancelled):
        registration_service.register(event.event_id, user_payload(1))
    registration_service.register(soon.event_id, user_payload(2))
    registration_service.register(soon.event_id, user_payload(3))
    registration_service.cancel_registration(soon.event_id, "user-3")  # must not be reminded
    event_service.cancel_event(cancelled.event_id)
    aws.drain_notifications()

    service = _service(aws, events_repo, regs_repo)
    summary = service.send_due_reminders(NOW)

    assert summary == {"events_checked": 1, "events_reminded": 1, "reminders_sent": 2, "failures": 0}
    messages = aws.drain_notifications()
    assert {m["attributes"]["user_id"] for m in messages} == {"user-1", "user-2"}
    assert all(m["attributes"]["notification_type"] == "EVENT_REMINDER" for m in messages)
    assert all(m["attributes"]["event_id"] == soon.event_id for m in messages)
    assert "Soon" in messages[0]["Subject"] and "Serverless" not in messages[0]["Subject"]
    assert events_repo.get(soon.event_id).reminder_sent_at is not None

    again = service.send_due_reminders(NOW + timedelta(minutes=15))  # idempotent
    assert again["reminders_sent"] == 0 and again["events_reminded"] == 0
    assert aws.drain_notifications() == []

    later_run = service.send_due_reminders(NOW + timedelta(hours=50))  # "Much later" enters the window
    assert later_run["reminders_sent"] == 1


def test_failed_publish_releases_claim_so_next_run_retries(
    aws, events_repo, regs_repo, event_service, registration_service, event_payload, user_payload, monkeypatch
):
    event = _event(event_service, event_payload, 3, "Flaky")
    registration_service.register(event.event_id, user_payload(1))
    aws.drain_notifications()
    service = _service(aws, events_repo, regs_repo)

    def failing_publish(**kwargs):
        raise RuntimeError("sns down")

    monkeypatch.setattr(aws.sns, "publish", failing_publish)
    summary = service.send_due_reminders(NOW)
    assert summary["failures"] == 1 and summary["reminders_sent"] == 0
    assert events_repo.get(event.event_id).reminder_sent_at is None

    monkeypatch.undo()
    assert service.send_due_reminders(NOW)["reminders_sent"] == 1


def test_rescheduling_clears_reminder_flag(
    aws, events_repo, regs_repo, event_service, registration_service, event_payload, user_payload
):
    event = _event(event_service, event_payload, 4, "Moves")
    registration_service.register(event.event_id, user_payload(1))
    service = _service(aws, events_repo, regs_repo)
    service.send_due_reminders(NOW)
    assert events_repo.get(event.event_id).reminder_sent_at

    new_start = NOW + timedelta(hours=8)
    event_service.update_event(
        event.event_id, {"start_time": to_iso(new_start), "end_time": to_iso(new_start + timedelta(hours=1))}
    )
    assert events_repo.get(event.event_id).reminder_sent_at is None


def test_lambda_handler_runs_against_real_wiring(aws, lambda_context, event_service, event_payload):
    # event_service uses the fixed clock (NOW); the handler uses the real clock, so nothing is due.
    event_service.create_event(event_payload())
    result = reminder_handler.send_reminders({"source": "eventbridge-scheduler"}, lambda_context)
    assert set(result) == {"events_checked", "events_reminded", "reminders_sent", "failures"}
    assert deps.reminder_service() is deps.reminder_service()
