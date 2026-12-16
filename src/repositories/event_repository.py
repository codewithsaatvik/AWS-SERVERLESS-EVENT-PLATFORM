"""DynamoDB access for Event items."""

from collections.abc import Iterator, Sequence
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from common.exceptions import ConflictError
from models import keys
from models.event import Event, EventStatus
from repositories.base import Page, query_page

GSI1_KEY_ATTRS = ("pk", "sk", "gsi1pk", "gsi1sk")


def _is_conditional_failure(exc: ClientError) -> bool:
    return exc.response["Error"]["Code"] == "ConditionalCheckFailedException"


class EventRepository:
    def __init__(self, table: Any) -> None:
        self._table = table

    def create(self, event: Event) -> None:
        try:
            self._table.put_item(Item=event.to_item(), ConditionExpression="attribute_not_exists(pk)")
        except ClientError as exc:
            if _is_conditional_failure(exc):
                raise ConflictError("Event already exists") from exc
            raise

    def get(self, event_id: str) -> Event | None:
        response = self._table.get_item(Key=keys.event_key(event_id), ConsistentRead=True)
        item = response.get("Item")
        return Event.from_item(item) if item else None

    def batch_get(self, event_ids: Sequence[str]) -> dict[str, Event]:
        found: dict[str, Event] = {}
        client = self._table.meta.client
        unique = list(dict.fromkeys(event_ids))
        for start in range(0, len(unique), 100):
            request: dict[str, Any] = {
                self._table.name: {"Keys": [keys.event_key(i) for i in unique[start : start + 100]]}
            }
            while request:
                response = client.batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(self._table.name, []):
                    found[item["event_id"]] = Event.from_item(item)
                request = response.get("UnprocessedKeys") or {}
        return found

    def query_by_start(
        self,
        *,
        from_time: str,
        to_time: str | None = None,
        status: EventStatus | None = None,
        limit: int = 25,
        start_key: dict[str, str] | None = None,
    ) -> Page[Event]:
        sort = Key("gsi1sk").between(from_time, f"{to_time}~") if to_time else Key("gsi1sk").gte(from_time)
        items, next_key = query_page(
            self._table,
            key_condition=Key("gsi1pk").eq(keys.EVENTS_GSI_PK) & sort,
            key_attrs=GSI1_KEY_ATTRS,
            index_name=keys.GSI1,
            filter_expression=Attr("status").eq(status.value) if status else None,
            limit=limit,
            start_key=start_key,
        )
        return Page([Event.from_item(i) for i in items], next_key)

    def iter_by_start(
        self, *, from_time: str, to_time: str | None = None, status: EventStatus | None = None
    ) -> Iterator[Event]:
        token: dict[str, str] | None = None
        while True:
            page = self.query_by_start(
                from_time=from_time, to_time=to_time, status=status, limit=100, start_key=token
            )
            yield from page.items
            token = page.next_key
            if not token:
                return

    def update_details(
        self, event_id: str, fields: dict[str, Any], *, now_iso: str, remove: Sequence[str] = ()
    ) -> Event:
        """Atomically update mutable fields on a SCHEDULED event."""
        names = {"#status": "status"}
        values: dict[str, Any] = {":updated_at": now_iso, ":scheduled": EventStatus.SCHEDULED.value}
        sets = ["updated_at = :updated_at"]
        condition = "attribute_exists(pk) AND #status = :scheduled"
        for index, (field, value) in enumerate(fields.items()):
            names[f"#f{index}"] = field
            values[f":v{index}"] = value
            sets.append(f"#f{index} = :v{index}")
            if field == "capacity":
                names["#confirmed"] = "confirmed_count"
                condition += f" AND #confirmed <= :v{index}"
        if "start_time" in fields:
            values[":gsi1sk"] = keys.event_gsi1_sk(fields["start_time"], event_id)
            sets.append("gsi1sk = :gsi1sk")
        expression = "SET " + ", ".join(sets)
        if remove:
            expression += " REMOVE " + ", ".join(remove)
        try:
            response = self._table.update_item(
                Key=keys.event_key(event_id),
                UpdateExpression=expression,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _is_conditional_failure(exc):
                raise ConflictError(
                    "Event is no longer editable, or capacity would drop below confirmed registrations"
                ) from exc
            raise
        return Event.from_item(response["Attributes"])

    def set_status(
        self, event_id: str, new_status: EventStatus, *, expected: EventStatus, now_iso: str
    ) -> Event:
        try:
            response = self._table.update_item(
                Key=keys.event_key(event_id),
                UpdateExpression="SET #status = :new, updated_at = :now",
                ConditionExpression="attribute_exists(pk) AND #status = :expected",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":new": new_status.value,
                    ":expected": expected.value,
                    ":now": now_iso,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _is_conditional_failure(exc):
                raise ConflictError(f"Event status is no longer {expected.value}") from exc
            raise
        return Event.from_item(response["Attributes"])

    def claim_reminder(self, event_id: str, now_iso: str) -> bool:
        """Idempotency guard: only one reminder run may claim an event."""
        try:
            self._table.update_item(
                Key=keys.event_key(event_id),
                UpdateExpression="SET reminder_sent_at = :now",
                ConditionExpression=(
                    "attribute_exists(pk) AND attribute_not_exists(reminder_sent_at) AND #status = :scheduled"
                ),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":now": now_iso, ":scheduled": EventStatus.SCHEDULED.value},
            )
        except ClientError as exc:
            if _is_conditional_failure(exc):
                return False
            raise
        return True

    def release_reminder(self, event_id: str) -> None:
        self._table.update_item(Key=keys.event_key(event_id), UpdateExpression="REMOVE reminder_sent_at")
