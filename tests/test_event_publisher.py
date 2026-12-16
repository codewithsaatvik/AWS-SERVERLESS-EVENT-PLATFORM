"""EventBridge publisher: payload shape and failure handling."""

import json

from services.event_publisher import EVENT_SOURCE, EventPublisher


class StubClient:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.entries = response or {"FailedEntryCount": 0}, error, []

    def put_events(self, Entries):
        if self.error:
            raise self.error
        self.entries.extend(Entries)
        return self.response


def test_publishes_structured_entry():
    client = StubClient()
    assert EventPublisher(client, "bus", "dev").publish("UserRegistered", {"event_id": "e1"}) is True
    entry = client.entries[0]
    assert entry["EventBusName"] == "bus" and entry["Source"] == EVENT_SOURCE
    detail = json.loads(entry["Detail"])
    assert detail["event_id"] == "e1" and detail["schema_version"] == "1.0" and detail["environment"] == "dev"


def test_failures_are_reported_not_raised():
    from botocore.exceptions import ClientError

    error = ClientError({"Error": {"Code": "Boom", "Message": "x"}}, "PutEvents")
    assert EventPublisher(StubClient(error=error), "bus", "dev").publish("X", {}) is False
    assert (
        EventPublisher(StubClient(response={"FailedEntryCount": 1}), "bus", "dev").publish("X", {}) is False
    )


def test_real_bus_accepts_events(aws):
    import boto3

    publisher = EventPublisher(boto3.client("events"), "event-platform-test", "test")
    assert publisher.publish("EventCreated", {"event_id": "e1"}) is True
