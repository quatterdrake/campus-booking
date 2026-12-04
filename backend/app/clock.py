"""Single source of 'now' so tests can freeze time."""
from datetime import datetime, timezone


def now() -> datetime:
    return datetime.now(timezone.utc)
