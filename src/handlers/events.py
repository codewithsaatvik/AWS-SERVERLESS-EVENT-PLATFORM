"""API Gateway handlers for event scheduling."""

from typing import Any

from common.http import ApiResult, api_handler, paginated, parse_body, path_param, query_params
from common.pagination import decode_token, parse_limit
from handlers import dependencies as deps


@api_handler
def create_event(event: dict[str, Any], context: Any) -> ApiResult:
    created = deps.event_service().create_event(parse_body(event))
    return 201, created.to_api()


@api_handler
def list_events(event: dict[str, Any], context: Any) -> ApiResult:
    params = query_params(event)
    page = deps.event_service().list_events(
        status=params.get("status"),
        from_time=params.get("from"),
        to_time=params.get("to"),
        limit=parse_limit(params.get("limit")),
        start_key=decode_token(params.get("next_token")),
    )
    return 200, paginated([e.to_api() for e in page.items], page.next_key)


@api_handler
def get_event(event: dict[str, Any], context: Any) -> ApiResult:
    return 200, deps.event_service().get_event(path_param(event, "event_id")).to_api()


@api_handler
def update_event(event: dict[str, Any], context: Any) -> ApiResult:
    updated = deps.event_service().update_event(path_param(event, "event_id"), parse_body(event))
    return 200, updated.to_api()


@api_handler
def cancel_event(event: dict[str, Any], context: Any) -> ApiResult:
    return 200, deps.event_service().cancel_event(path_param(event, "event_id")).to_api()
