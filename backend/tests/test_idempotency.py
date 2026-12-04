"""Idempotency-Key semantics for POST /bookings and POST /admin/rooms/{id}/blocks."""
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Booking, IdempotencyKey
from tests.conftest import booking_body, idem


def count(model) -> int:
    with SessionLocal() as s:
        return s.scalar(select(func.count()).select_from(model))


def test_retry_with_same_key_returns_same_booking(client, user, campus):
    h = idem(user["headers"], "retry-key-1")
    first = client.post("/bookings", json=booking_body(campus["small"]), headers=h)
    second = client.post("/bookings", json=booking_body(campus["small"]), headers=h)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert count(Booking) == 1


def test_same_key_different_body_is_rejected(client, user, campus):
    h = idem(user["headers"], "retry-key-2")
    client.post("/bookings", json=booking_body(campus["small"]), headers=h)
    r = client.post("/bookings", json=booking_body(campus["small"], "12:00", "13:00"), headers=h)
    assert r.status_code == 422 and r.json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert count(Booking) == 1


def test_failed_request_does_not_burn_the_key(client, user, other_user, campus):
    client.post("/bookings", json=booking_body(campus["small"]), headers=idem(other_user["headers"], "theirs-1"))
    h = idem(user["headers"], "retry-key-3")
    assert client.post("/bookings", json=booking_body(campus["small"]), headers=h).status_code == 409
    assert count(IdempotencyKey) == 1  # only the successful one is stored

    client.post("/bookings/1/cancel", headers=other_user["headers"])
    r = client.post("/bookings", json=booking_body(campus["small"]), headers=h)  # same key, now succeeds
    assert r.status_code == 201


def test_keys_are_scoped_per_user(client, user, other_user, campus):
    a = client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "shared-key"))
    b = client.post("/bookings", json=booking_body(campus["large"]), headers=idem(other_user["headers"], "shared-key"))
    assert a.status_code == b.status_code == 201 and a.json()["id"] != b.json()["id"]


def test_replay_works_even_after_rules_would_now_reject(client, user, campus, frozen):
    """A retry that arrives after the booking start still gets the original answer, not IN_PAST."""
    from datetime import datetime, timezone
    h = idem(user["headers"], "late-retry-1")
    first = client.post("/bookings", json=booking_body(campus["small"]), headers=h)
    frozen(datetime(2026, 3, 5, 6, 0, tzinfo=timezone.utc))
    again = client.post("/bookings", json=booking_body(campus["small"]), headers=h)
    assert again.status_code == 201 and again.json() == first.json()
