"""DynamoDB access for registrations, including the atomic seat-locking transactions."""

from collections.abc import Iterator
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from common.exceptions import ConflictError, DuplicateRegistrationError, InternalError
from models import keys
from models.event import Event, EventStatus
from models.registration import Registration, RegistrationStatus
from repositories.base import Page, query_page


class SeatNotAvailableError(Exception):
    """The event row rejected the seat claim (full, not SCHEDULED or already started)."""


def _cancellation_codes(exc: ClientError) -> list[str]:
    return [reason.get("Code", "None") for reason in exc.response.get("CancellationReasons", [])]


class RegistrationRepository:
    def __init__(self, table: Any) -> None:
        self._table = table

    def get(self, event_id: str, user_id: str) -> Registration | None:
        response = self._table.get_item(Key=keys.registration_key(event_id, user_id), ConsistentRead=True)
        item = response.get("Item")
        return Registration.from_item(item) if item else None

    def register(self, event: Event, registration: Registration, *, now_iso: str) -> None:
        """Claim a seat atomically.

        Both writes succeed or neither does:
        1. Put the registration unless an active (CONFIRMED) one exists -> no duplicate bookings.
        2. Increment ``confirmed_count`` only while ``confirmed_count < capacity`` on a SCHEDULED
           event that has not started -> overbooking is impossible, whatever the concurrency.
        """
        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table.name,
                            "Item": registration.to_item(),
                            "ConditionExpression": "attribute_not_exists(pk) OR #status = :cancelled",
                            "ExpressionAttributeNames": {"#status": "status"},
                            "ExpressionAttributeValues": {":cancelled": RegistrationStatus.CANCELLED.value},
                        }
                    },
                    {
                        "Update": {
                            "TableName": self._table.name,
                            "Key": keys.event_key(event.event_id),
                            "UpdateExpression": "ADD #confirmed :one SET updated_at = :now",
                            "ConditionExpression": (
                                "attribute_exists(pk) AND #status = :scheduled "
                                "AND #confirmed < #capacity AND #start > :now"
                            ),
                            "ExpressionAttributeNames": {
                                "#status": "status",
                                "#confirmed": "confirmed_count",
                                "#capacity": "capacity",
                                "#start": "start_time",
                            },
                            "ExpressionAttributeValues": {
                                ":one": 1,
                                ":now": now_iso,
                                ":scheduled": EventStatus.SCHEDULED.value,
                            },
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = _cancellation_codes(exc)
            if codes and codes[0] == "ConditionalCheckFailed":
                raise DuplicateRegistrationError(
                    "User already has an active registration for this event",
                    details={"event_id": event.event_id, "user_id": registration.user_id},
                ) from exc
            if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                raise SeatNotAvailableError from exc
            if "TransactionConflict" in codes:
                raise ConflictError("Concurrent update in progress, please retry") from exc
            raise

    def cancel(self, event_id: str, user_id: str, *, now_iso: str) -> None:
        """Atomically mark the registration CANCELLED and release the seat."""
        try:
            self._table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self._table.name,
                            "Key": keys.registration_key(event_id, user_id),
                            "UpdateExpression": "SET #status = :cancelled, cancelled_at = :now",
                            "ConditionExpression": "attribute_exists(pk) AND #status = :confirmed",
                            "ExpressionAttributeNames": {"#status": "status"},
                            "ExpressionAttributeValues": {
                                ":cancelled": RegistrationStatus.CANCELLED.value,
                                ":confirmed": RegistrationStatus.CONFIRMED.value,
                                ":now": now_iso,
                            },
                        }
                    },
                    {
                        "Update": {
                            "TableName": self._table.name,
                            "Key": keys.event_key(event_id),
                            "UpdateExpression": "ADD #confirmed :minus_one SET updated_at = :now",
                            "ConditionExpression": "attribute_exists(pk) AND #confirmed > :zero",
                            "ExpressionAttributeNames": {"#confirmed": "confirmed_count"},
                            "ExpressionAttributeValues": {":minus_one": -1, ":zero": 0, ":now": now_iso},
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            codes = _cancellation_codes(exc)
            if codes and codes[0] == "ConditionalCheckFailed":
                raise ConflictError("Registration is not active (already cancelled?)") from exc
            if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                raise InternalError("Seat counter is inconsistent for this event") from exc
            raise

    def query_for_event(
        self,
        event_id: str,
        *,
        status: RegistrationStatus | None = None,
        limit: int = 50,
        start_key: dict[str, str] | None = None,
    ) -> Page[Registration]:
        items, next_key = query_page(
            self._table,
            key_condition=Key("pk").eq(keys.event_pk(event_id))
            & Key("sk").begins_with(keys.REGISTRATION_SK_PREFIX),
            key_attrs=("pk", "sk"),
            filter_expression=Attr("status").eq(status.value) if status else None,
            limit=limit,
            start_key=start_key,
        )
        return Page([Registration.from_item(i) for i in items], next_key)

    def iter_for_event(
        self, event_id: str, *, status: RegistrationStatus | None = None
    ) -> Iterator[Registration]:
        token: dict[str, str] | None = None
        while True:
            page = self.query_for_event(event_id, status=status, limit=100, start_key=token)
            yield from page.items
            token = page.next_key
            if not token:
                return

    def list_for_user(self, user_id: str, *, status: RegistrationStatus | None = None) -> list[Registration]:
        results: list[Registration] = []
        token: dict[str, str] | None = None
        while True:
            items, token = query_page(
                self._table,
                key_condition=Key("gsi2pk").eq(keys.user_pk(user_id)),
                key_attrs=("pk", "sk", "gsi2pk", "gsi2sk"),
                index_name=keys.GSI2,
                filter_expression=Attr("status").eq(status.value) if status else None,
                limit=100,
                start_key=token,
            )
            results.extend(Registration.from_item(i) for i in items)
            if not token:
                return results
