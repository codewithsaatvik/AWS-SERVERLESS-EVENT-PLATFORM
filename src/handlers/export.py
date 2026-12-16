"""Roster export: API route (POST /events/{event_id}/exports) *or* direct/async invocation.

Direct payload example: {"event_id": "<id>", "format": "csv", "include_cancelled": false}
"""

from typing import Any

from common.exceptions import DomainError
from common.http import ApiResult, api_handler, parse_body, path_param
from common.logger import bind_context, clear_context, get_logger
from handlers import dependencies as deps

logger = get_logger("export_handler")


@api_handler
def _api(event: dict[str, Any], context: Any) -> ApiResult:
    body = parse_body(event)
    result = deps.export_service().export_roster(
        path_param(event, "event_id"),
        fmt=str(body.get("format", "csv")),
        include_cancelled=bool(body.get("include_cancelled", False)),
    )
    return 201, result


def export_roster(event: dict[str, Any], context: Any) -> dict[str, Any]:
    if "requestContext" in event:  # API Gateway
        return _api(event, context)
    bind_context(request_id=getattr(context, "aws_request_id", None))
    try:
        result = deps.export_service().export_roster(
            str(event["event_id"]),
            fmt=str(event.get("format", "csv")),
            include_cancelled=bool(event.get("include_cancelled", False)),
        )
        logger.info("roster_export_complete", extra={"key": result["key"]})
        return result
    except KeyError as exc:
        raise DomainError(f"Missing field: {exc}") from exc
    finally:
        clear_context()
