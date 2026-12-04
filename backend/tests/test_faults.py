"""Fault injection inside the process: dependencies fail, the service degrades the documented way.
(scripts/fault_injection.sh does the same against the real docker-compose stack.)"""
import redis
from sqlalchemy import create_engine

from app import cache, db
from app.routers import misc
from tests.conftest import booking_body, idem


class DeadRedis:
    """Every call fails like a Redis node that is down or partitioned away."""

    def __getattr__(self, _name):
        def fail(*_a, **_k):
            raise redis.ConnectionError("Connection refused (injected)")
        return fail


def test_redis_down_reads_fall_back_to_postgres(client, user, campus, monkeypatch):
    monkeypatch.setattr(cache, "_client", DeadRedis())
    r = client.get(f"/rooms/{campus['small']}/schedule?date=2026-03-05", headers=user["headers"])
    assert r.status_code == 200 and r.json()["source"] == "db"


def test_redis_down_bookings_still_work_and_stay_correct(client, user, other_user, campus, monkeypatch):
    monkeypatch.setattr(cache, "_client", DeadRedis())
    assert client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "nr-1-key-xyz")).status_code == 201
    r = client.post("/bookings", json=booking_body(campus["small"]), headers=idem(other_user["headers"], "nr-2-key-xyz"))
    assert r.status_code == 409  # correctness comes from PostgreSQL, not from the cache


def test_health_reports_redis_down_but_stays_in_rotation(client, monkeypatch):
    monkeypatch.setattr(cache, "_client", DeadRedis())
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["cache"].startswith("down")
    assert "x-instance" in r.headers


def test_postgres_down_returns_503_with_retry_after(client, user, campus, monkeypatch):
    dead = create_engine("postgresql+psycopg://campus:campus@127.0.0.1:1/none", connect_args={"connect_timeout": 1})
    monkeypatch.setattr(misc, "engine", dead)
    db.SessionLocal.configure(bind=dead)
    try:
        r = client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "pg-down-1"))
        assert r.status_code == 503 and r.headers["retry-after"] == "2"
        assert r.json()["code"] == "DB_UNAVAILABLE"
        assert client.get("/rooms", headers=user["headers"]).status_code == 503
        health = client.get("/health")
        assert health.status_code == 503 and health.json()["database"] == "down"  # nginx/healthcheck drop it
    finally:
        db.SessionLocal.configure(bind=db.engine)

    # Database is back: the client retries with the same key and gets exactly one booking.
    r = client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "pg-down-1"))
    assert r.status_code == 201


def test_stale_cache_cannot_cause_double_booking(client, user, other_user, campus, monkeypatch):
    """Even if invalidation is lost (Redis blip after commit), the schedule may be stale for TTL seconds,
    but a second booking is still refused by the exclusion constraint."""
    url = f"/rooms/{campus['small']}/schedule?date=2026-03-05"
    client.get(url, headers=user["headers"])  # warm cache: empty schedule
    monkeypatch.setattr(cache, "invalidate_room", lambda room_id: None)  # lose the invalidation
    client.post("/bookings", json=booking_body(campus["small"]), headers=idem(user["headers"], "stale-1-key-xyz"))
    stale = client.get(url, headers=user["headers"]).json()
    assert stale["source"] == "cache" and stale["busy"] == []  # PACELC "EL": stale read accepted
    r = client.post("/bookings", json=booking_body(campus["small"]), headers=idem(other_user["headers"], "stale-2-key-xyz"))
    assert r.status_code == 409  # "C" on the write path is never traded away
