"""Buildings, rooms, equipment and room schedules (read side + admin catalog writes)."""
from datetime import date, datetime

from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import cache, clock
from app.config import settings
from app.db import SessionLocal
from app.errors import DomainError, not_found
from app.models import ACTIVE_STATUSES, Booking, Building, Equipment, Room, RoomEquipment
from app.schemas import BuildingIn, RoomIn, RoomPatch
from app.services.rules import day_opening_hours


def room_to_dict(room: Room) -> dict:
    return {
        "id": room.id,
        "building_id": room.building_id,
        "building_code": room.building.code,
        "number": room.number,
        "capacity": room.capacity,
        "is_active": room.is_active,
        "equipment": {re.equipment.code: re.quantity for re in room.equipment},
    }


# ---------- buildings ----------

def list_buildings(session: Session) -> list[Building]:
    return list(session.scalars(select(Building).order_by(Building.code)))


def create_building(data: BuildingIn) -> Building:
    try:
        with SessionLocal.begin() as session:
            building = Building(code=data.code, name=data.name, address=data.address)
            session.add(building)
            session.flush()
            return building
    except IntegrityError:
        raise DomainError(409, "DUPLICATE", f"Building {data.code} already exists")


# ---------- rooms ----------

def _equipment_ids(session: Session, codes: list[str]) -> dict[str, int]:
    found = dict(session.execute(select(Equipment.code, Equipment.id).where(Equipment.code.in_(codes))).all())
    missing = sorted(set(codes) - set(found))
    if missing:
        raise DomainError(422, "UNKNOWN_EQUIPMENT", f"Unknown equipment: {', '.join(missing)}")
    return found


def create_room(data: RoomIn) -> dict:
    try:
        with SessionLocal.begin() as session:
            if session.get(Building, data.building_id) is None:
                raise not_found("Building")
            ids = _equipment_ids(session, [e.code for e in data.equipment])
            room = Room(building_id=data.building_id, number=data.number, capacity=data.capacity)
            room.equipment = [RoomEquipment(equipment_id=ids[e.code], quantity=e.quantity) for e in data.equipment]
            session.add(room)
            session.flush()
            session.refresh(room)
            return room_to_dict(room)
    except IntegrityError:
        raise DomainError(409, "DUPLICATE", f"Room {data.number} already exists in this building")


def update_room(room_id: int, patch: RoomPatch) -> dict:
    with SessionLocal.begin() as session:
        # FOR UPDATE waits for in-flight bookings that hold FOR SHARE on this room,
        # so a room cannot be deactivated "in the middle" of a booking transaction.
        room = session.scalar(select(Room).where(Room.id == room_id).with_for_update())
        if room is None:
            raise not_found("Room")
        if patch.capacity is not None:
            room.capacity = patch.capacity
        if patch.is_active is not None:
            room.is_active = patch.is_active
        session.flush()
        result = room_to_dict(room)
    cache.invalidate_room(room_id)
    return result


def get_room(session: Session, room_id: int) -> dict:
    room = session.get(Room, room_id)
    if room is None:
        raise not_found("Room")
    return room_to_dict(room)


def search_rooms(
    session: Session,
    building_id: int | None,
    min_capacity: int | None,
    equipment: list[str],
    free_from: datetime | None,
    free_to: datetime | None,
    limit: int,
    offset: int,
) -> list[dict]:
    # Strict validation: a half-given window or a misspelled equipment code would otherwise be
    # ignored silently and return rooms the client did not ask for.
    if (free_from is None) != (free_to is None):
        raise DomainError(422, "INVALID_PERIOD", "free_from and free_to must be given together")
    equipment = sorted(set(equipment))
    if equipment:
        _equipment_ids(session, equipment)  # 422 UNKNOWN_EQUIPMENT, same as the admin endpoint

    stmt = select(Room).where(Room.is_active.is_(True))
    if building_id is not None:
        stmt = stmt.where(Room.building_id == building_id)
    if min_capacity is not None:
        stmt = stmt.where(Room.capacity >= min_capacity)
    for code in equipment:
        stmt = stmt.where(
            exists().where(
                RoomEquipment.room_id == Room.id,
                RoomEquipment.equipment_id == Equipment.id,
                Equipment.code == code,
            )
        )
    if free_from is not None:
        if free_to <= free_from:
            raise DomainError(422, "INVALID_PERIOD", "free_to must be after free_from")
        # Same overlap operator the exclusion constraint uses, so the GiST index helps here too.
        overlap = func.tstzrange(Booking.starts_at, Booking.ends_at, "[)").op("&&")(
            func.tstzrange(free_from, free_to, "[)")
        )
        stmt = stmt.where(
            ~exists().where(Booking.room_id == Room.id, Booking.status.in_(ACTIVE_STATUSES), overlap)
        )
    stmt = stmt.order_by(Room.building_id, Room.number).limit(limit).offset(offset)
    return [room_to_dict(r) for r in session.scalars(stmt)]


def room_schedule(session: Session, room_id: int, day: date) -> dict:
    """Busy intervals of one room for one campus day. Read-through cache, TTL-bounded staleness."""
    cached = cache.get_schedule(room_id, day.isoformat())
    if cached is not None:
        cached["source"] = "cache"
        return cached

    if session.get(Room, room_id) is None:
        raise not_found("Room")
    opens, closes = day_opening_hours(day, settings)
    rows = session.scalars(
        select(Booking)
        .where(
            Booking.room_id == room_id,
            Booking.status.in_(ACTIVE_STATUSES),
            Booking.starts_at < closes,
            Booking.ends_at > opens,
        )
        .order_by(Booking.starts_at)
    )
    result = {
        "room_id": room_id,
        "date": day.isoformat(),
        "timezone": settings.timezone.key,
        "open_from": opens.isoformat(),
        "open_until": closes.isoformat(),
        "busy": [
            {
                "booking_id": b.id,
                "starts_at": b.starts_at.isoformat(),
                "ends_at": b.ends_at.isoformat(),
                "status": b.status,
                "kind": b.kind,
            }
            for b in rows
        ],
    }
    cache.put_schedule(room_id, day.isoformat(), result)
    result["source"] = "db"
    return result


def today_local() -> date:
    return clock.now().astimezone(settings.timezone).date()
