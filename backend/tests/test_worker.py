"""Worker jobs: no-show release, outbox delivery, idempotency key purge, crash tolerance."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError

from app import worker
from app.db import SessionLocal
from app.models import Booking, IdempotencyKey, Notification
from app.services import jobs
from tests.conftest import NOW, booking_body, idem


def status_of(bid):
    with SessionLocal() as s:
        return s.scalar(select(Booking.status).where(Booking.id == bid))


def test_no_show_released_after_grace_and_slot_reopens(client, user, other_user, campus, frozen):
    bid = client.post("/bookings", json=booking_body(campus["small"], "10:00", "12:00"),
                      headers=idem(user["headers"], "ns-1-key-xyz")).json()["id"]

    frozen(datetime(2026, 3, 5, 5, 14, tzinfo=timezone.utc))  # 10:14, still in grace period
    assert jobs.release_no_shows() == []
    frozen(datetime(2026, 3, 5, 5, 16, tzinfo=timezone.utc))  # 10:16
    assert jobs.release_no_shows() == [bid]
    assert status_of(bid) == "no_show"

    # The remaining part of the slot is free for someone else now.
    r = client.post("/bookings", json=booking_body(campus["small"], "10:30", "11:30"), headers=idem(other_user["headers"], "ns-2-key-xyz"))
    assert r.status_code == 201


def test_checked_in_and_maintenance_are_not_no_shows(client, user, admin, campus, frozen):
    bid = client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "ci-1-key-xyz")).json()["id"]
    client.post(f"/admin/rooms/{campus['large']}/blocks", headers=idem(admin["headers"], "blk-ns-1"),
                json={"title": "Paint", "starts_at": "2026-03-05T09:00:00+05:00", "ends_at": "2026-03-05T18:00:00+05:00"})
    frozen(datetime(2026, 3, 5, 5, 5, tzinfo=timezone.utc))
    client.post(f"/bookings/{bid}/check-in", headers=user["headers"])
    frozen(datetime(2026, 3, 5, 8, 0, tzinfo=timezone.utc))
    assert jobs.release_no_shows() == []


def test_notifications_dispatched_once(client, user, campus):
    client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "n-1-key-xyz"))
    assert jobs.dispatch_notifications() == 1
    assert jobs.dispatch_notifications() == 0
    n = client.get("/notifications/me", headers=user["headers"]).json()[0]
    assert n["status"] == "sent" and n["sent_at"] is not None


def test_failing_delivery_is_retried_then_marked_failed(client, user, campus, monkeypatch):
    client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "n-2-key-xyz"))

    def broken(session, n):
        raise RuntimeError("SMTP down")

    monkeypatch.setattr(jobs, "deliver", broken)
    for _ in range(jobs.MAX_DELIVERY_ATTEMPTS):
        assert jobs.dispatch_notifications() == 0
    with SessionLocal() as s:
        row = s.scalar(select(Notification))
    assert row.status == "failed" and row.attempts == jobs.MAX_DELIVERY_ATTEMPTS


def test_purge_old_idempotency_keys(client, user, campus):
    client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "old-key-1"))
    client.post("/bookings", json=booking_body(campus["large"]), headers=idem(user["headers"], "new-key-1"))
    with SessionLocal.begin() as s:
        s.execute(update(IdempotencyKey).where(IdempotencyKey.key == "old-key-1")
                  .values(created_at=NOW - timedelta(hours=25)))
        s.execute(update(IdempotencyKey).where(IdempotencyKey.key == "new-key-1").values(created_at=NOW))
    assert jobs.purge_idempotency_keys() == 1
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(IdempotencyKey)) == 1


def test_worker_tick_runs_all_jobs(monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, "release_no_shows", lambda: calls.append("no_show"))
    monkeypatch.setattr(jobs, "dispatch_notifications", lambda: calls.append("notify"))
    monkeypatch.setattr(jobs, "purge_idempotency_keys", lambda: calls.append("purge") or 3)
    worker.tick(0)
    worker.tick(1)
    assert calls == ["no_show", "notify", "purge", "no_show", "notify"]


def test_worker_loop_survives_database_outage(monkeypatch):
    ticks = []

    def flaky_tick(n):
        ticks.append(n)
        if n == 0:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))
        if n == 1:
            raise RuntimeError("unexpected")
        worker._running = False

    monkeypatch.setattr(worker, "tick", flaky_tick)
    monkeypatch.setattr(worker, "INTERVAL_SECONDS", 0)
    monkeypatch.setattr(worker.signal, "signal", lambda *a: None)
    worker._running = True
    worker.main()
    assert ticks == [0, 1, 2]
    worker._stop(15, None)
    assert worker._running is False
