"""Shared DynamoDB query pagination helper."""

from dataclasses import dataclass
from typing import Any

from botocore.exceptions import ClientError

from common.exceptions import ValidationError


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    next_key: dict[str, str] | None = None


def query_page(
    table: Any,
    *,
    key_condition: Any,
    key_attrs: tuple[str, ...],
    limit: int,
    index_name: str | None = None,
    filter_expression: Any | None = None,
    start_key: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str] | None]:
    """Query until ``limit`` matching items are collected (filters apply after ``Limit``)."""
    items: list[dict[str, Any]] = []
    exclusive = start_key
    while True:
        kwargs: dict[str, Any] = {"KeyConditionExpression": key_condition, "Limit": limit}
        if index_name:
            kwargs["IndexName"] = index_name
        if filter_expression is not None:
            kwargs["FilterExpression"] = filter_expression
        if exclusive:
            kwargs["ExclusiveStartKey"] = exclusive
        try:
            response = table.query(**kwargs)
        except ClientError as exc:
            if start_key and exc.response["Error"]["Code"] == "ValidationException":
                raise ValidationError("Invalid next_token", details={"field": "next_token"}) from exc
            raise
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if len(items) > limit:
            items = items[:limit]
            return items, {attr: items[-1][attr] for attr in key_attrs}
        if len(items) == limit:
            return items, last_key
        if not last_key:
            return items, None
        exclusive = last_key
