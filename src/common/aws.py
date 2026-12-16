"""Lazily created, cached boto3 clients/resources (reused across warm Lambda invocations)."""

from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config

from common.config import get_settings

_CONFIG = Config(retries={"max_attempts": 5, "mode": "standard"}, user_agent_extra="event-platform/1.0")


@lru_cache
def dynamodb_table() -> Any:
    table_name = get_settings().table_name  # fail fast with a clear ConfigurationError
    return boto3.resource("dynamodb", config=_CONFIG).Table(table_name)


@lru_cache
def events_client() -> Any:
    return boto3.client("events", config=_CONFIG)


@lru_cache
def sns_client() -> Any:
    return boto3.client("sns", config=_CONFIG)


@lru_cache
def s3_client() -> Any:
    return boto3.client(
        "s3", config=Config(signature_version="s3v4", retries={"max_attempts": 5, "mode": "standard"})
    )


def clear_clients() -> None:
    for factory in (dynamodb_table, events_client, sns_client, s3_client):
        factory.cache_clear()
