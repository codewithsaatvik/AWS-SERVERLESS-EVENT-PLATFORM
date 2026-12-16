"""API Gateway (HTTP API, payload v2) helpers and the error-mapping decorator."""

import base64
import binascii
import json
from collections.abc import Callable
from functools import wraps
from typing import Any

from common.exceptions import DomainError, ValidationError
from common.logger import bind_context, clear_context, get_logger
from common.pagination import encode_token
from common.serialization import dumps

logger = get_logger("http")

ApiResult = tuple[int, Any]


def json_response(status_code: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": dumps(body),
    }


def error_response(
    status_code: int, code: str, message: str, details: dict[str, Any] | None, request_id: str | None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message, "request_id": request_id}
    if details:
        error["details"] = details
    return json_response(status_code, {"error": error})


def parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body")
    if raw in (None, ""):
        return {}
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw).decode()
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise ValidationError("Request body is not valid base64 text") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError("Request body must be valid JSON") from exc
    if not isinstance(data, dict):
        raise ValidationError("Request body must be a JSON object")
    return data


def path_param(event: dict[str, Any], name: str) -> str:
    value = (event.get("pathParameters") or {}).get(name)
    if not value:
        raise ValidationError(f"Missing path parameter: {name}", details={"field": name})
    return value


def query_params(event: dict[str, Any]) -> dict[str, str]:
    return dict(event.get("queryStringParameters") or {})


def paginated(items: list[dict[str, Any]], next_key: dict[str, str] | None) -> dict[str, Any]:
    return {"items": items, "count": len(items), "next_token": encode_token(next_key)}


def api_handler(func: Callable[[dict[str, Any], Any], ApiResult]) -> Callable[[dict[str, Any], Any], dict]:
    """Wrap a handler returning ``(status, body)``; map exceptions to JSON error responses."""

    @wraps(func)
    def wrapper(event: dict[str, Any], context: Any) -> dict[str, Any]:
        request_id = (event.get("requestContext") or {}).get("requestId") or getattr(
            context, "aws_request_id", None
        )
        bind_context(request_id=request_id, route=event.get("routeKey"))
        try:
            status, body = func(event, context)
            logger.info("request_completed", extra={"status_code": status})
            return json_response(status, body)
        except DomainError as exc:
            if exc.status_code >= 500:
                logger.exception("domain_error_5xx", extra={"error_code": exc.code})
                return error_response(500, exc.code, "An unexpected error occurred", None, request_id)
            logger.warning("request_rejected", extra={"status_code": exc.status_code, "error_code": exc.code})
            return error_response(exc.status_code, exc.code, exc.message, exc.details, request_id)
        except Exception:
            logger.exception("unhandled_error")
            return error_response(500, "INTERNAL_ERROR", "An unexpected error occurred", None, request_id)
        finally:
            clear_context()

    return wrapper
