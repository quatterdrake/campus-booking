"""Test isolation strategy:
- one real PostgreSQL test database (TEST_DATABASE_URL), schema rebuilt by Alembic once per session,
  so tests exercise the real migration, the real EXCLUDE constraint and real row locks;
- every test starts from TRUNCATE ... RESTART IDENTITY, so tests do not depend on each other;
- Redis is replaced by fakeredis (fault tests swap in a broken client);
- time is frozen through app.clock.now so business rules are deterministic.
"""
import os
from datetime import datetime, timezone

os.environ["DATABASE_URL"] = os.getenv(
    "TEST_DATABASE_URL", "postgresql+psycopg://campus:campus@localhost:5433/campus_test"
)

import fakeredis  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import cache, clock, security  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Building, Equipment, Room, RoomEquipment, User  # noqa: E402

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Wednesday 4 March 2026, 09:00 in Almaty (UTC+5) == 04:00 UTC
NOW = datetime(2026, 3, 4, 4, 0, tzinfo=timezone.utc)
TABLES = "notifications, idempotency_keys, booking_events, bookings, room_equipment, equipment, rooms, buildings, users"


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "migrations"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    monkeypatch.setattr(cache, "_client", fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(clock, "now", lambda: NOW)
    # Tests move the clock forward by up to a few days; keep test tokens valid across that.
    monkeypatch.setattr(settings, "jwt_ttl_minutes", 7 * 24 * 60)
    yield


@pytest.fixture
def frozen(monkeypatch):
    """Move the frozen clock: frozen(datetime) inside a test."""
    def _set(moment: datetime):
        monkeypatch.setattr(clock, "now", lambda: moment)
    return _set


@pytest.fixture
def client():
    return TestClient(app)


# ---------- data helpers ----------

def make_user(email: str = "user@campus.kz", role: str = "user") -> dict:
    with SessionLocal.begin() as s:
        u = User(email=email, password_hash="x", full_name="Test User", role=role)
        s.add(u)
        s.flush()
        uid = u.id
    return {"id": uid, "role": role, "headers": {"Authorization": f"Bearer {security.create_token(uid, role)}"}}


@pytest.fixture
def user():
    return make_user("user@campus.kz")


@pytest.fixture
def other_user():
    return make_user("other@campus.kz")


@pytest.fixture
def admin():
    return make_user("admin@campus.kz", role="admin")


@pytest.fixture
def campus():
    """Building MAIN with rooms: 1 = cap 10 + projector, 2 = cap 50 + projector+pc, 3 = inactive."""
    with SessionLocal.begin() as s:
        b = Building(code="MAIN", name="Main Building")
        projector, pc = Equipment(code="projector", name="Projector"), Equipment(code="pc", name="PC")
        s.add_all([b, projector, pc])
        s.flush()
        r1 = Room(building_id=b.id, number="101", capacity=10, is_active=True)
        r2 = Room(building_id=b.id, number="102", capacity=50, is_active=True)
        r3 = Room(building_id=b.id, number="103", capacity=20, is_active=False)
        s.add_all([r1, r2, r3])
        s.flush()
        s.add_all([
            RoomEquipment(room_id=r1.id, equipment_id=projector.id, quantity=1),
            RoomEquipment(room_id=r2.id, equipment_id=projector.id, quantity=1),
            RoomEquipment(room_id=r2.id, equipment_id=pc.id, quantity=25),
        ])
        return {"building_id": b.id, "small": r1.id, "large": r2.id, "inactive": r3.id}


def at(hh_mm: str, day: str = "2026-03-05") -> str:
    """ISO timestamp in campus time. Default day = tomorrow relative to NOW."""
    return f"{day}T{hh_mm}:00+05:00"


def booking_body(room_id: int, start: str = "10:00", end: str = "11:00", day: str = "2026-03-05", **extra) -> dict:
    body = {"room_id": room_id, "title": "Study group", "attendees": 5, "starts_at": at(start, day), "ends_at": at(end, day)}
    body.update(extra)
    return body


def idem(headers: dict, key: str) -> dict:
    return {**headers, "Idempotency-Key": key}
