"""Triggered by EventBridge Scheduler (rate(15 minutes) by default)."""

from typing import Any

from common.logger import bind_context, clear_context, get_logger
from common.timeutil import utc_now
from handlers import dependencies as deps

logger = get_logger("reminder_handler")


def send_reminders(event: dict[str, Any], context: Any) -> dict[str, int]:
    bind_context(request_id=getattr(context, "aws_request_id", None))
    try:
        return deps.reminder_service().send_due_reminders(utc_now())
    finally:
        clear_context()
