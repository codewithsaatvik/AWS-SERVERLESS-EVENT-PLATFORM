"""Shared fixtures: moto-backed AWS resources plus service wiring with a controllable clock."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from moto import mock_aws

from common.timeutil import to_iso
from handlers import dependencies as deps
from repositories.event_repository import EventRepository
from repositories.registration_repository import RegistrationRepository
from services.event_service import EventService
from services.registration_service import RegistrationService

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
TABLE = "event-platform-test-events"
BUS = "event-platform-test"
BUCKET = "event-platform-test-exports"


class FakeClock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: int) -> None:
        self.now += timedelta(**kwargs)


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def publish(self, detail_type: str, detail: dict[str, Any]) -> bool:
        self.events.append((detail_type, detail))
        return True

    def types(self) -> list[str]:
        return [t for t, _ in self.events]


@dataclass
class AwsEnv:
    table: Any
    sns: Any
    sqs: Any
    queue_url: str
    topic_arn: str
    s3: Any
    notifications: list[dict[str, Any]] = field(default_factory=list)

    def drain_notifications(self) -> list[dict[str, Any]]:
        """Return every SNS message delivered to the test SQS subscription."""
        messages: list[dict[str, Any]] = []
        while True:
            response = self.sqs.receive_message(QueueUrl=self.queue_url, MaxNumberOfMessages=10)
            batch = response.get("Messages", [])
            if not batch:
                return messages
            for message in batch:
                envelope = json.loads(message["Body"])
                envelope["attributes"] = {
                    k: v["Value"] for k, v in envelope.get("MessageAttributes", {}).items()
                }
                messages.append(envelope)
                self.sqs.delete_message(QueueUrl=self.queue_url, ReceiptHandle=message["ReceiptHandle"])


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch):
    for key, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
    }.items():
        monkeypatch.setenv(key, value)
    with mock_aws():
        ddb = boto3.resource("dynamodb")
        table = ddb.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"}
                for name in ("pk", "sk", "gsi1pk", "gsi1sk", "gsi2pk", "gsi2sk")
            ],
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "gsi1",
                    "KeySchema": [
                        {"AttributeName": "gsi1pk", "KeyType": "HASH"},
                        {"AttributeName": "gsi1sk", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "gsi2",
                    "KeySchema": [
                        {"AttributeName": "gsi2pk", "KeyType": "HASH"},
                        {"AttributeName": "gsi2sk", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
        )
        boto3.client("events").create_event_bus(Name=BUS)
        sns = boto3.client("sns")
        topic_arn = sns.create_topic(Name="notifications")["TopicArn"]
        sqs = boto3.client("sqs")
        queue_url = sqs.create_queue(QueueName="notification-sink")["QueueUrl"]
        queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"][
            "QueueArn"
        ]
        sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=queue_arn)
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=BUCKET)

        monkeypatch.setenv("ENVIRONMENT", "test")
        monkeypatch.setenv("TABLE_NAME", TABLE)
        monkeypatch.setenv("EVENT_BUS_NAME", BUS)
        monkeypatch.setenv("TOPIC_ARN", topic_arn)
        monkeypatch.setenv("EXPORT_BUCKET", BUCKET)
        monkeypatch.setenv("REMINDER_WINDOW_HOURS", "24")
        deps.clear_caches()
        yield AwsEnv(table=table, sns=sns, sqs=sqs, queue_url=queue_url, topic_arn=topic_arn, s3=s3)
        deps.clear_caches()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def publisher() -> RecordingPublisher:
    return RecordingPublisher()


@pytest.fixture
def events_repo(aws: AwsEnv) -> EventRepository:
    return EventRepository(aws.table)


@pytest.fixture
def regs_repo(aws: AwsEnv) -> RegistrationRepository:
    return RegistrationRepository(aws.table)


@pytest.fixture
def event_service(events_repo, publisher, clock) -> EventService:
    return EventService(events_repo, publisher, clock)


@pytest.fixture
def registration_service(events_repo, regs_repo, publisher, clock) -> RegistrationService:
    return RegistrationService(events_repo, regs_repo, publisher, clock)


@pytest.fixture
def event_payload():
    def build(**overrides: Any) -> dict[str, Any]:
        payload = {
            "title": "Serverless Meetup",
            "description": "Talks and pizza",
            "start_time": to_iso(NOW + timedelta(days=4)),
            "end_time": to_iso(NOW + timedelta(days=4, hours=3)),
            "timezone": "Asia/Kolkata",
            "capacity": 2,
        }
        payload.update(overrides)
        return payload

    return build


@pytest.fixture
def user_payload():
    def build(n: int = 1, **overrides: Any) -> dict[str, Any]:
        payload = {"user_id": f"user-{n}", "name": f"User {n}", "email": f"user{n}@example.com"}
        payload.update(overrides)
        return payload

    return build


@pytest.fixture
def lambda_context() -> SimpleNamespace:
    return SimpleNamespace(aws_request_id="req-test-1", function_name="test")


def api_event(
    method: str,
    path: str,
    *,
    route: str | None = None,
    body: Any = None,
    path_params: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build an API Gateway HTTP API (payload v2.0) event."""
    return {
        "version": "2.0",
        "routeKey": route or f"{method} {path}",
        "rawPath": path,
        "headers": {"content-type": "application/json"},
        "queryStringParameters": query,
        "pathParameters": path_params,
        "requestContext": {"requestId": "api-req-1", "http": {"method": method, "path": path}},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }
