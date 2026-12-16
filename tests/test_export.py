"""Roster export to S3."""

import csv
import io
import json

import pytest

from common.exceptions import NotFoundError, ValidationError
from handlers import export as export_handler
from services.export_service import ExportService
from tests.conftest import BUCKET, api_event


@pytest.fixture
def export_service(aws, events_repo, regs_repo, clock):
    return ExportService(events_repo, regs_repo, aws.s3, BUCKET, 900, clock)


def _seed(event_service, registration_service, event_payload, user_payload):
    event = event_service.create_event(event_payload(capacity=5))
    registration_service.register(event.event_id, user_payload(1))
    registration_service.register(event.event_id, user_payload(2, name='=HYPERLINK("http://evil")'))
    registration_service.register(event.event_id, user_payload(3))
    registration_service.cancel_registration(event.event_id, "user-3")
    return event


def test_csv_export_writes_encrypted_object_and_returns_key(
    aws, export_service, event_service, registration_service, event_payload, user_payload
):
    event = _seed(event_service, registration_service, event_payload, user_payload)

    result = export_service.export_roster(event.event_id)

    assert result["key"].startswith(f"rosters/{event.event_id}/") and result["key"].endswith(".csv")
    assert result["registrations"] == 2 and result["download_url"].startswith("https://")
    stored = aws.s3.get_object(Bucket=BUCKET, Key=result["key"])
    assert stored["ServerSideEncryption"] == "AES256"
    rows = list(csv.DictReader(io.StringIO(stored["Body"].read().decode())))
    assert [r["user_id"] for r in rows] == ["user-1", "user-2"]
    assert rows[1]["name"].startswith("'=")  # formula injection neutralised


def test_json_export_can_include_cancelled(
    aws, export_service, event_service, registration_service, event_payload, user_payload
):
    event = _seed(event_service, registration_service, event_payload, user_payload)
    result = export_service.export_roster(event.event_id, fmt="json", include_cancelled=True)
    document = json.loads(aws.s3.get_object(Bucket=BUCKET, Key=result["key"])["Body"].read())
    assert document["event"]["event_id"] == event.event_id
    assert {r["status"] for r in document["registrations"]} == {"CONFIRMED", "CANCELLED"}
    assert len(document["registrations"]) == 3


def test_export_errors(export_service):
    with pytest.raises(NotFoundError):
        export_service.export_roster("missing")
    with pytest.raises(ValidationError):
        export_service.export_roster("missing", fmt="xml")


def test_handler_supports_api_and_direct_invocation(
    aws, lambda_context, event_service, registration_service, event_payload, user_payload
):
    event = _seed(event_service, registration_service, event_payload, user_payload)

    api = export_handler.export_roster(
        api_event("POST", "/x", path_params={"event_id": event.event_id}, body={"format": "json"}),
        lambda_context,
    )
    assert api["statusCode"] == 201 and json.loads(api["body"])["format"] == "json"

    direct = export_handler.export_roster({"event_id": event.event_id}, lambda_context)
    assert direct["key"].endswith(".csv") and direct["registrations"] == 2
    assert aws.s3.head_object(Bucket=BUCKET, Key=direct["key"])["ContentLength"] > 0

    missing = export_handler.export_roster(
        api_event("POST", "/x", path_params={"event_id": "nope"}), lambda_context
    )
    assert missing["statusCode"] == 404
