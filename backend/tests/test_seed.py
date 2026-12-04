"""Seeding must be safe to run on every container start."""
from sqlalchemy import func, select

from app import seed
from app.db import SessionLocal
from app.models import Room, User


def test_seed_is_idempotent():
    seed.main()
    seed.main()
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Room)) == len(seed.ROOMS)
        roles = sorted(s.scalars(select(User.role)))
    assert roles == ["admin", "user"]
