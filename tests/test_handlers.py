"""API handlers: status-code mapping (201/200/400/404/409/500) and response shapes."""

import json
from datetime import timedelta

from common.timeutil import to_iso, utc_now
from handlers import dependencies as deps
from handlers import events as event_handlers
from handlers import registrations as reg_handlers
from tests.conftest import api_event


def _body(response):
    return json.loads(response["body"])


def _future(days: int, hours: int = 0) -> str:
    return to_iso(utc_now() + timedelta(days=days, hours=hours))


def _create(ctx, capacity=2):
    payload = {
        "title": "API Event",
        "start_time": _future(3),
        "end_time": _future(3, 2),
        "timezone": "UTC",
        "capacity": capacity,
    }
    response = event_handlers.create_event(api_event("POST", "/events", body=payload), ctx)
    assert response["statusCode"] == 201
    return _body(response)


def test_create_and_get_event(aws, lambda_context):
    created = _create(lambda_context)
    assert created["remaining_seats"] == 2

    response = event_handlers.get_event(
        api_event("GET", "/events/x", path_params={"event_id": created["event_id"]}), lambda_context
    )
    assert response["statusCode"] == 200
    assert response["headers"]["Content-Type"] == "application/json"
    assert _body(response)["title"] == "API Event"


def test_validation_errors_map_to_400(aws, lambda_context):
    bad = {"title": "x", "start_time": _future(2), "end_time": _future(1), "capacity": 5}
    response = event_handlers.create_event(api_event("POST", "/events", body=bad), lambda_context)
    assert response["statusCode"] == 400
    error = _body(response)["error"]
    assert error["code"] == "VALIDATION_ERROR" and error["request_id"] == "api-req-1"

    malformed = api_event("POST", "/events")
    malformed["body"] = "{not json"
    assert event_handlers.create_event(malformed, lambda_context)["statusCode"] == 400
    array_body = api_event("POST", "/events", body=[1, 2])
    assert event_handlers.create_event(array_body, lambda_context)["statusCode"] == 400


def test_missing_resources_map_to_404(aws, lambda_context):
    response = event_handlers.get_event(
        api_event("GET", "/events/nope", path_params={"event_id": "nope"}), lambda_context
    )
    assert response["statusCode"] == 404
    assert _body(response)["error"]["code"] == "NOT_FOUND"


def test_full_event_and_duplicates_map_to_409(aws, lambda_context):
    created = _create(lambda_context, capacity=1)
    params = {"event_id": created["event_id"]}

    def register(user: str):
        body = {"user_id": user, "name": user, "email": f"{user}@example.com"}
        return reg_handlers.register(api_event("POST", "/r", path_params=params, body=body), lambda_context)

    assert register("alice")["statusCode"] == 201
    duplicate = register("alice")
    assert duplicate["statusCode"] == 409
    assert _body(duplicate)["error"]["code"] == "DUPLICATE_REGISTRATION"
    full = register("bob")
    assert full["statusCode"] == 409
    assert _body(full)["error"]["code"] == "EVENT_FULL"

    cancel = reg_handlers.cancel_registration(
        api_event("DELETE", "/r", path_params={**params, "user_id": "alice"}), lambda_context
    )
    assert cancel["statusCode"] == 200 and _body(cancel)["status"] == "CANCELLED"
    assert register("bob")["statusCode"] == 201


def test_list_endpoints_and_pagination(aws, lambda_context):
    for _ in range(3):
        _create(lambda_context)
    page1 = _body(
        event_handlers.list_events(api_event("GET", "/events", query={"limit": "2"}), lambda_context)
    )
    assert page1["count"] == 2 and page1["next_token"]
    page2 = _body(
        event_handlers.list_events(
            api_event("GET", "/events", query={"limit": "2", "next_token": page1["next_token"]}),
            lambda_context,
        )
    )
    assert page2["count"] == 1 and page2["next_token"] is None

    assert (
        event_handlers.list_events(api_event("GET", "/events", query={"limit": "0"}), lambda_context)[
            "statusCode"
        ]
        == 400
    )
    assert (
        event_handlers.list_events(api_event("GET", "/events", query={"next_token": "%%%"}), lambda_context)[
            "statusCode"
        ]
        == 400
    )


def test_list_registrations_endpoints(aws, lambda_context):
    created = _create(lambda_context)
    params = {"event_id": created["event_id"]}
    reg_handlers.register(
        api_event("POST", "/r", path_params=params, body={"user_id": "u1", "name": "U", "email": "u@e.co"}),
        lambda_context,
    )
    roster = _body(
        reg_handlers.list_event_registrations(api_event("GET", "/r", path_params=params), lambda_context)
    )
    assert roster["count"] == 1 and roster["items"][0]["user_id"] == "u1"

    mine = _body(
        reg_handlers.list_user_registrations(
            api_event("GET", "/u", path_params={"user_id": "u1"}), lambda_context
        )
    )
    assert mine["items"][0]["event"]["event_id"] == created["event_id"]

    missing = reg_handlers.list_event_registrations(
        api_event("GET", "/r", path_params={"event_id": "nope"}), lambda_context
    )
    assert missing["statusCode"] == 404


def test_patch_and_delete_event(aws, lambda_context):
    created = _create(lambda_context)
    params = {"event_id": created["event_id"]}
    patched = event_handlers.update_event(
        api_event("PATCH", "/e", path_params=params, body={"capacity": 10}), lambda_context
    )
    assert patched["statusCode"] == 200 and _body(patched)["capacity"] == 10
    deleted = event_handlers.cancel_event(api_event("DELETE", "/e", path_params=params), lambda_context)
    assert _body(deleted)["status"] == "CANCELLED"
    assert (
        event_handlers.cancel_event(api_event("DELETE", "/e", path_params=params), lambda_context)[
            "statusCode"
        ]
        == 409
    )


def test_unexpected_errors_map_to_500_without_leaking_details(aws, lambda_context, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(deps.event_service(), "get_event", boom)
    response = event_handlers.get_event(api_event("GET", "/e", path_params={"event_id": "x"}), lambda_context)
    assert response["statusCode"] == 500
    body = _body(response)["error"]
    assert body["code"] == "INTERNAL_ERROR" and "secret" not in response["body"]


def test_missing_configuration_returns_500(monkeypatch, lambda_context):
    deps.clear_caches()
    monkeypatch.delenv("TABLE_NAME", raising=False)
    response = event_handlers.get_event(api_event("GET", "/e", path_params={"event_id": "x"}), lambda_context)
    assert response["statusCode"] == 500
    assert _body(response)["error"]["code"] == "CONFIGURATION_ERROR"
    deps.clear_caches()
