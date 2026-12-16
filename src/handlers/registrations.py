"""API Gateway handlers for seat registrations."""

from typing import Any

from common.http import ApiResult, api_handler, paginated, parse_body, path_param, query_params
from common.pagination import decode_token, parse_limit
from handlers import dependencies as deps


@api_handler
def register(event: dict[str, Any], context: Any) -> ApiResult:
    registration = deps.registration_service().register(path_param(event, "event_id"), parse_body(event))
    return 201, registration.to_api()


@api_handler
def cancel_registration(event: dict[str, Any], context: Any) -> ApiResult:
    cancelled = deps.registration_service().cancel_registration(
        path_param(event, "event_id"), path_param(event, "user_id")
    )
    return 200, cancelled.to_api()


@api_handler
def list_event_registrations(event: dict[str, Any], context: Any) -> ApiResult:
    params = query_params(event)
    page = deps.registration_service().list_for_event(
        path_param(event, "event_id"),
        status=params.get("status"),
        limit=parse_limit(params.get("limit"), default=50),
        start_key=decode_token(params.get("next_token")),
    )
    return 200, paginated([r.to_api() for r in page.items], page.next_key)


@api_handler
def list_user_registrations(event: dict[str, Any], context: Any) -> ApiResult:
    params = query_params(event)
    pairs = deps.registration_service().list_for_user(
        path_param(event, "user_id"), status=params.get("status")
    )
    items = [{**registration.to_api(), "event": ev.to_api()} for registration, ev in pairs]
    return 200, paginated(items, None)
