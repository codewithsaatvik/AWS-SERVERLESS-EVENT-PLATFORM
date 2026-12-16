"""Environment-driven settings."""

import os
from dataclasses import dataclass
from functools import lru_cache

from common.exceptions import ConfigurationError


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ConfigurationError(f"Missing required environment variable: {name}")
    return value


@dataclass(frozen=True)
class Settings:
    environment: str
    table_name: str
    event_bus_name: str
    topic_arn: str
    export_bucket: str
    reminder_window_hours: int = 24
    export_url_ttl_seconds: int = 900


@lru_cache
def get_settings() -> Settings:
    return Settings(
        environment=os.environ.get("ENVIRONMENT", "dev"),
        table_name=_required("TABLE_NAME"),
        event_bus_name=_required("EVENT_BUS_NAME"),
        topic_arn=_required("TOPIC_ARN"),
        export_bucket=_required("EXPORT_BUCKET"),
        reminder_window_hours=int(os.environ.get("REMINDER_WINDOW_HOURS", "24")),
        export_url_ttl_seconds=int(os.environ.get("EXPORT_URL_TTL_SECONDS", "900")),
    )
