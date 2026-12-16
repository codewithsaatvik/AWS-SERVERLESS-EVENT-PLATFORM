"""Registration entity (one item per user per event; re-registration reuses the item)."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from common.exceptions import ValidationError
from models import keys
from models.validators import parse_email, parse_string, parse_user_id, require_object


class RegistrationStatus(StrEnum):
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class Registration:
    event_id: str
    user_id: str
    name: str
    email: str
    status: RegistrationStatus
    registered_at: str
    cancelled_at: str | None = None

    def to_item(self) -> dict[str, Any]:
        item: dict[str, Any] = {
            **keys.registration_key(self.event_id, self.user_id),
            "entity_type": "REGISTRATION",
            "event_id": self.event_id,
            "user_id": self.user_id,
            "name": self.name,
            "email": self.email,
            "status": self.status.value,
            "registered_at": self.registered_at,
            "gsi2pk": keys.user_pk(self.user_id),
            "gsi2sk": keys.event_pk(self.event_id),
        }
        if self.cancelled_at:
            item["cancelled_at"] = self.cancelled_at
        return item

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> "Registration":
        return cls(
            event_id=item["event_id"],
            user_id=item["user_id"],
            name=item["name"],
            email=item["email"],
            status=RegistrationStatus(item["status"]),
            registered_at=item["registered_at"],
            cancelled_at=item.get("cancelled_at"),
        )

    def to_api(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "user_id": self.user_id,
            "name": self.name,
            "email": self.email,
            "status": self.status.value,
            "registered_at": self.registered_at,
            "cancelled_at": self.cancelled_at,
        }


@dataclass(frozen=True, slots=True)
class RegistrationCreate:
    user_id: str
    name: str
    email: str

    @classmethod
    def from_payload(cls, payload: Any) -> "RegistrationCreate":
        body = require_object(payload)
        missing = [f for f in ("user_id", "name", "email") if f not in body]
        if missing:
            raise ValidationError(
                f"Missing required fields: {', '.join(missing)}", details={"fields": missing}
            )
        return cls(
            user_id=parse_user_id(body["user_id"]),
            name=parse_string(body["name"], "name", max_length=120),
            email=parse_email(body["email"]),
        )
