"""EventBridge target: converts domain events into SNS notifications."""

from typing import Any

from common.logger import bind_context, clear_context, get_logger
from handlers import dependencies as deps

logger = get_logger("notification_handler")


def process_domain_event(event: dict[str, Any], context: Any) -> dict[str, Any]:
    detail_type = event.get("detail-type", "")
    bind_context(request_id=getattr(context, "aws_request_id", None), detail_type=detail_type)
    try:
        sent = deps.notification_service().handle_domain_event(detail_type, event.get("detail", {}))
        logger.info("notifications_sent", extra={"count": sent})
        return {"detail_type": detail_type, "notifications_sent": sent}
    except Exception:
        logger.exception("notification_failed")
        raise  # let EventBridge retry, then route to the DLQ
    finally:
        clear_context()
