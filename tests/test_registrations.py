"""Atomic seat locking, duplicate prevention, cancellation and re-registration."""

import pytest

from common.exceptions import (
    ConflictError,
    DuplicateRegistrationError,
    EventFullError,
    EventNotOpenError,
    NotFoundError,
    ValidationError,
)
from models.registration import RegistrationStatus


def _count(events_repo, event_id):
    return events_repo.get(event_id).confirmed_count


def test_register_increments_seats_and_emits_event(
    event_service, registration_service, event_payload, user_payload, events_repo, publisher
):
    event = event_service.create_event(event_payload())
    registration = registration_service.register(event.event_id, user_payload(1))

    assert registration.status is RegistrationStatus.CONFIRMED
    assert _count(events_repo, event.event_id) == 1
    assert events_repo.get(event.event_id).remaining_seats == 1
    assert publisher.types()[-1] == "UserRegistered"
    assert publisher.events[-1][1]["email"] == "user1@example.com"


def test_overbooking_is_rejected(
    event_service, registration_service, event_payload, user_payload, events_repo
):
    event = event_service.create_event(event_payload(capacity=2))
    registration_service.register(event.event_id, user_payload(1))
    registration_service.register(event.event_id, user_payload(2))

    with pytest.raises(EventFullError):
        registration_service.register(event.event_id, user_payload(3))

    assert _count(events_repo, event.event_id) == 2
    assert registration_service._registrations.get(event.event_id, "user-3") is None  # no orphan row


def test_transaction_is_authoritative_when_precheck_is_stale(
    event_service, registration_service, event_payload, user_payload, events_repo, monkeypatch
):
    """Simulate losing a race: the pre-check sees a stale snapshot with a free seat,
    but the conditional write on the event row must still refuse the booking."""
    event = event_service.create_event(event_payload(capacity=1))
    registration_service.register(event.event_id, user_payload(1))

    real_get = events_repo.get
    stale = real_get(event.event_id)
    object.__setattr__(stale, "confirmed_count", 0)  # frozen dataclass: bypass for the simulation
    calls = {"n": 0}

    def get_with_stale_first_read(event_id):
        calls["n"] += 1
        return stale if calls["n"] == 1 else real_get(event_id)

    monkeypatch.setattr(events_repo, "get", get_with_stale_first_read)

    with pytest.raises(EventFullError):
        registration_service.register(event.event_id, user_payload(2))

    monkeypatch.undo()
    assert _count(events_repo, event.event_id) == 1


def test_duplicate_registration_rejected_without_consuming_a_seat(
    event_service, registration_service, event_payload, user_payload, events_repo
):
    event = event_service.create_event(event_payload(capacity=5))
    registration_service.register(event.event_id, user_payload(1))

    with pytest.raises(DuplicateRegistrationError) as excinfo:
        registration_service.register(event.event_id, user_payload(1))

    assert excinfo.value.status_code == 409
    assert _count(events_repo, event.event_id) == 1


def test_cancellation_releases_seat_atomically(
    event_service, registration_service, event_payload, user_payload, events_repo, publisher
):
    event = event_service.create_event(event_payload(capacity=1))
    registration_service.register(event.event_id, user_payload(1))
    with pytest.raises(EventFullError):
        registration_service.register(event.event_id, user_payload(2))

    cancelled = registration_service.cancel_registration(event.event_id, "user-1")

    assert cancelled.status is RegistrationStatus.CANCELLED
    assert cancelled.cancelled_at is not None
    assert _count(events_repo, event.event_id) == 0
    assert publisher.types()[-1] == "RegistrationCanceled"
    registration_service.register(event.event_id, user_payload(2))  # freed seat is reusable
    assert _count(events_repo, event.event_id) == 1


def test_cancel_errors(event_service, registration_service, event_payload, user_payload, events_repo):
    event = event_service.create_event(event_payload())
    with pytest.raises(NotFoundError):
        registration_service.cancel_registration(event.event_id, "ghost")
    with pytest.raises(NotFoundError):
        registration_service.cancel_registration("missing-event", "user-1")
    registration_service.register(event.event_id, user_payload(1))
    registration_service.cancel_registration(event.event_id, "user-1")
    with pytest.raises(ConflictError):
        registration_service.cancel_registration(event.event_id, "user-1")
    assert _count(events_repo, event.event_id) == 0  # never goes negative


def test_user_can_reregister_after_cancelling(
    event_service, registration_service, event_payload, user_payload, events_repo, regs_repo
):
    event = event_service.create_event(event_payload())
    registration_service.register(event.event_id, user_payload(1))
    registration_service.cancel_registration(event.event_id, "user-1")

    again = registration_service.register(event.event_id, user_payload(1, name="Renamed"))

    assert again.status is RegistrationStatus.CONFIRMED
    stored = regs_repo.get(event.event_id, "user-1")
    assert stored.status is RegistrationStatus.CONFIRMED and stored.name == "Renamed"
    assert stored.cancelled_at is None
    assert _count(events_repo, event.event_id) == 1


def test_registration_closed_for_cancelled_started_or_missing_events(
    event_service, registration_service, event_payload, user_payload, clock
):
    cancelled = event_service.create_event(event_payload())
    event_service.cancel_event(cancelled.event_id)
    with pytest.raises(EventNotOpenError):
        registration_service.register(cancelled.event_id, user_payload(1))

    started = event_service.create_event(event_payload())
    clock.advance(days=5)
    with pytest.raises(EventNotOpenError, match="started"):
        registration_service.register(started.event_id, user_payload(1))

    with pytest.raises(NotFoundError):
        registration_service.register("nope", user_payload(1))


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"user_id": "u1", "name": "A"},
        {"user_id": "bad id!", "name": "A", "email": "a@b.co"},
        {"user_id": "u1", "name": "A", "email": "not-an-email"},
        {"user_id": "u1", "name": "", "email": "a@b.co"},
    ],
)
def test_registration_payload_validation(event_service, registration_service, event_payload, bad):
    event = event_service.create_event(event_payload())
    with pytest.raises(ValidationError):
        registration_service.register(event.event_id, bad)


def test_list_registrations_for_event_and_for_user(
    event_service, registration_service, event_payload, user_payload
):
    first = event_service.create_event(event_payload(title="First"))
    second = event_service.create_event(
        event_payload(title="Second", start_time="2026-12-30T10:00:00Z", end_time="2026-12-30T12:00:00Z")
    )
    registration_service.register(first.event_id, user_payload(1))
    registration_service.register(first.event_id, user_payload(2))
    registration_service.register(second.event_id, user_payload(1))
    registration_service.cancel_registration(first.event_id, "user-2")

    roster = registration_service.list_for_event(first.event_id)
    assert {r.user_id for r in roster.items} == {"user-1", "user-2"}
    confirmed = registration_service.list_for_event(first.event_id, status="CONFIRMED")
    assert [r.user_id for r in confirmed.items] == ["user-1"]
    with pytest.raises(NotFoundError):
        registration_service.list_for_event("missing")

    mine = registration_service.list_for_user("user-1")
    assert [(r.event_id, e.title) for r, e in mine] == [
        (first.event_id, "First"),
        (second.event_id, "Second"),
    ]
    assert registration_service.list_for_user("user-2", status="CONFIRMED") == []
    assert registration_service.list_for_user("nobody") == []
