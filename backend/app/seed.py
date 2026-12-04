"""Idempotent seed data: `python -m app.seed`. Safe to run on every container start."""
import logging
import os

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app import security
from app.db import SessionLocal
from app.models import Building, Equipment, Room, RoomEquipment, User

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("seed")

EQUIPMENT = [
    ("projector", "Projector"),
    ("whiteboard", "Whiteboard"),
    ("pc", "Desktop computer"),
    ("video_conf", "Video-conferencing kit"),
    ("speakers", "Speaker system"),
]

BUILDINGS = [
    ("MAIN", "Main Building", "Almaty, Abay Ave 8"),
    ("LIB", "Library", "Almaty, Abay Ave 10"),
    ("LAB", "Engineering Labs", "Almaty, Abay Ave 12"),
]

# building code, room number, capacity, {equipment: qty}
ROOMS = [
    ("MAIN", "101", 120, {"projector": 2, "speakers": 1, "whiteboard": 1}),
    ("MAIN", "204", 40, {"projector": 1, "whiteboard": 2}),
    ("MAIN", "205", 40, {"projector": 1, "whiteboard": 2}),
    ("MAIN", "310", 12, {"video_conf": 1, "whiteboard": 1}),
    ("LIB", "G1", 6, {"whiteboard": 1}),
    ("LIB", "G2", 6, {"whiteboard": 1}),
    ("LIB", "G3", 10, {"video_conf": 1, "whiteboard": 1}),
    ("LAB", "L1", 30, {"pc": 30, "projector": 1}),
    ("LAB", "L2", 24, {"pc": 24, "projector": 1}),
]


def upsert_user(session, email: str, password: str, full_name: str, role: str) -> None:
    exists = session.scalar(select(User.id).where(func.lower(User.email) == email.lower()))
    if exists is None:
        session.add(User(email=email.lower(), password_hash=security.hash_password(password), full_name=full_name, role=role))
        log.info("created %s %s", role, email)


def main() -> None:
    with SessionLocal.begin() as session:
        upsert_user(session, os.getenv("ADMIN_EMAIL", "admin@campus.kz"),
                    os.getenv("ADMIN_PASSWORD", "Admin12345!"), "Campus Administrator", "admin")
        upsert_user(session, "student@campus.kz", "Student123!", "Demo Student", "user")

        session.execute(insert(Equipment).values([{"code": c, "name": n} for c, n in EQUIPMENT])
                        .on_conflict_do_nothing(index_elements=["code"]))
        session.execute(insert(Building).values([{"code": c, "name": n, "address": a} for c, n, a in BUILDINGS])
                        .on_conflict_do_nothing(index_elements=["code"]))
        session.flush()

        buildings = dict(session.execute(select(Building.code, Building.id)).all())
        equipment = dict(session.execute(select(Equipment.code, Equipment.id)).all())
        created = 0
        for code, number, capacity, items in ROOMS:
            room_id = session.scalar(
                insert(Room).values(building_id=buildings[code], number=number, capacity=capacity)
                .on_conflict_do_nothing(constraint="uq_rooms_building_number").returning(Room.id)
            )
            if room_id is None:
                continue
            created += 1
            session.add_all(RoomEquipment(room_id=room_id, equipment_id=equipment[e], quantity=q) for e, q in items.items())
        log.info("seed done: %d new rooms", created)


if __name__ == "__main__":
    main()
