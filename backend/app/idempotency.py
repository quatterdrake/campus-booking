"""Idempotency keys for mutating requests.

The key is claimed *inside the same transaction* as the business change:
  - first request: INSERT succeeds → execute → store the response → COMMIT (atomically with the booking)
  - retry after success: INSERT conflicts → return the stored response, nothing executes again
  - parallel duplicate: its INSERT blocks on the unique index until the first transaction ends;
    after COMMIT it sees the stored response, after ROLLBACK its own INSERT wins and it executes
  - failed request (4xx/5xx): the transaction rolls back together with the key, so a retry runs again
"""
import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.errors import DomainError
from app.models import IdempotencyKey


def request_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def claim(session: Session, user_id: int, key: str, endpoint: str, payload: dict) -> tuple[int, dict] | None:
    """Returns None if this request is new, or (status_code, body) to replay."""
    digest = request_hash(payload)
    inserted = session.execute(
        insert(IdempotencyKey)
        .values(user_id=user_id, key=key, endpoint=endpoint, request_hash=digest)
        .on_conflict_do_nothing(constraint="uq_idempotency_user_key")
        .returning(IdempotencyKey.id)
    ).scalar_one_or_none()
    if inserted is not None:
        return None

    saved = session.execute(
        select(IdempotencyKey).where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
    ).scalar_one()
    if saved.endpoint != endpoint or saved.request_hash != digest:
        raise DomainError(422, "IDEMPOTENCY_KEY_REUSED", "Idempotency-Key was already used for a different request")
    return saved.status_code, saved.response_body


def store(session: Session, user_id: int, key: str, status_code: int, body: dict) -> None:
    row = session.execute(
        select(IdempotencyKey).where(IdempotencyKey.user_id == user_id, IdempotencyKey.key == key)
    ).scalar_one()
    row.status_code = status_code
    row.response_body = body
