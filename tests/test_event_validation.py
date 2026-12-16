"""Event creation / update validation."""

from datetime import timedelta

import pytest

from common.exceptions import ConflictError, NotFoundError, ValidationError
from common.timeutil import to_iso
from models.event import EventStatus
from tests.conftest import NOW


def test_create_event_persists_and_publishes(event_service, event_payload, publisher, events_repo):
    event = event_service.create_event(event_payload())

    assert event.status is EventStatus.SCHEDULED
    assert event.confirmed_count == 0
    assert event.remaining_seats == 2
    stored = events_repo.get(event.event_id)
    assert stored == event
    assert publisher.types() == ["EventCreated"]
    assert publisher.events[0][1]["event_id"] == event.event_id


def test_end_time_must_be_after_start_time(event_service, event_payload):
    payload = event_payload()
    payload["end_time"] = payload["start_time"]
    with pytest.raises(ValidationError, match="end_time must be after start_time"):
        event_service.create_event(payload)


@pytest.mark.parametrize("capacity", [0, -5, "10", 1.5, True, None, 10_000_000])
def test_capacity_must_be_positive_integer(event_service, event_payload, capacity):
    with pytest.raises(ValidationError):
        event_service.create_event(event_payload(capacity=capacity))


@pytest.mark.parametrize(
    "bad_start",
    ["2026-12-20 10:00", "2026-12-20T10:00:00", "2026-12-20T10:00:00+05:30", "tomorrow", 12345],
)
def test_start_time_must_be_iso_utc(event_service, event_payload, bad_start):
    with pytest.raises(ValidationError):
        event_service.create_event(event_payload(start_time=bad_start))


def test_start_time_must_be_in_the_future(event_service, event_payload):
    with pytest.raises(ValidationError, match="future"):
        event_service.create_event(
            event_payload(
                start_time=to_iso(NOW - timedelta(hours=2)), end_time=to_iso(NOW + timedelta(hours=1))
            )
        )


def test_invalid_timezone_and_missing_fields_and_unknown_fields(event_service, event_payload):
    with pytest.raises(ValidationError, match="timezone"):
        event_service.create_event(event_payload(timezone="Mars/Olympus"))
    with pytest.raises(ValidationError, match="Missing required fields"):
        event_service.create_event({"title": "x"})
    with pytest.raises(ValidationError, match="Unknown fields"):
        event_service.create_event(event_payload(organizer="me"))
    with pytest.raises(ValidationError, match="SCHEDULED"):
        event_service.create_event(event_payload(status="CANCELLED"))


def test_update_changes_fields_and_reindexes_start_time(event_service, event_payload, events_repo):
    event = event_service.create_event(event_payload())
    new_start = to_iso(NOW + timedelta(days=6))
    updated = event_service.update_event(
        event.event_id,
        {"title": "Renamed", "start_time": new_start, "end_time": to_iso(NOW + timedelta(days=6, hours=2))},
    )
    assert updated.title == "Renamed"
    page = events_repo.query_by_start(from_time=to_iso(NOW + timedelta(days=5)))
    assert [e.event_id for e in page.items] == [event.event_id]
    assert (
        events_repo.query_by_start(from_time=to_iso(NOW), to_time=to_iso(NOW + timedelta(days=5))).items == []
    )


def test_update_rejects_inverted_schedule_and_unknown_event(event_service, event_payload):
    event = event_service.create_event(event_payload())
    with pytest.raises(ValidationError):
        event_service.update_event(event.event_id, {"end_time": to_iso(NOW + timedelta(days=1))})
    with pytest.raises(NotFoundError):
        event_service.update_event("does-not-exist", {"title": "x"})
    with pytest.raises(ValidationError, match="immutable"):
        event_service.update_event(event.event_id, {"confirmed_count": 0})


def test_capacity_cannot_drop_below_confirmed_count(
    event_service, registration_service, event_payload, user_payload
):
    event = event_service.create_event(event_payload(capacity=3))
    registration_service.register(event.event_id, user_payload(1))
    registration_service.register(event.event_id, user_payload(2))

    with pytest.raises(ConflictError) as excinfo:
        event_service.update_event(event.event_id, {"capacity": 1})
    assert excinfo.value.details == {"confirmed_count": 2, "requested_capacity": 1}

    assert event_service.update_event(event.event_id, {"capacity": 2}).remaining_seats == 0


def test_cancel_event_and_completed_transition(event_service, event_payload, publisher, clock):
    event = event_service.create_event(event_payload())
    cancelled = event_service.cancel_event(event.event_id)
    assert cancelled.status is EventStatus.CANCELLED
    assert "EventCanceled" in publisher.types()
    with pytest.raises(ConflictError):
        event_service.cancel_event(event.event_id)
    with pytest.raises(ConflictError):
        event_service.update_event(event.event_id, {"title": "late edit"})

    other = event_service.create_event(event_payload())
    with pytest.raises(ConflictError, match="before it has started"):
        event_service.update_event(other.event_id, {"status": "COMPLETED"})
    clock.advance(days=5)
    assert event_service.update_event(other.event_id, {"status": "COMPLETED"}).status is EventStatus.COMPLETED


def test_list_events_filters_and_paginates(event_service, event_payload):
    for day in (2, 3, 4):
        event_service.create_event(
            event_payload(
                title=f"Day {day}",
                start_time=to_iso(NOW + timedelta(days=day)),
                end_time=to_iso(NOW + timedelta(days=day, hours=1)),
            )
        )
    cancelled = event_service.create_event(event_payload(title="Cancelled one"))
    event_service.cancel_event(cancelled.event_id)

    first = event_service.list_events(limit=2)
    assert [e.title for e in first.items] == ["Day 2", "Day 3"]
    assert first.next_key is not None
    second = event_service.list_events(limit=2, start_key=first.next_key)
    assert [e.title for e in second.items] == ["Day 4"]
    assert second.next_key is None

    everything = event_service.list_events(status="ALL")
    assert len(everything.items) == 4
    assert [e.title for e in event_service.list_events(status="cancelled").items] == ["Cancelled one"]
    windowed = event_service.list_events(to_time=to_iso(NOW + timedelta(days=2, hours=12)))
    assert [e.title for e in windowed.items] == ["Day 2"]
    with pytest.raises(ValidationError):
        event_service.list_events(status="bogus")
