"""Single-table key builders. Keep every key format in one place."""

METADATA_SK = "METADATA"
REGISTRATION_SK_PREFIX = "REG#"
EVENTS_GSI_PK = "EVENTS"
GSI1 = "gsi1"  # events by start time
GSI2 = "gsi2"  # registrations by user


def event_pk(event_id: str) -> str:
    return f"EVENT#{event_id}"


def event_key(event_id: str) -> dict[str, str]:
    return {"pk": event_pk(event_id), "sk": METADATA_SK}


def registration_sk(user_id: str) -> str:
    return f"{REGISTRATION_SK_PREFIX}{user_id}"


def registration_key(event_id: str, user_id: str) -> dict[str, str]:
    return {"pk": event_pk(event_id), "sk": registration_sk(user_id)}


def user_pk(user_id: str) -> str:
    return f"USER#{user_id}"


def event_gsi1_sk(start_time: str, event_id: str) -> str:
    return f"{start_time}#{event_id}"
