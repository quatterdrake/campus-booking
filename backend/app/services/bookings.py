"""Booking write path. Every public function is ONE database transaction.

Concurrency controls (see docs/LLD.md, section "Concurrency controls"):
  1. EXCLUDE constraint on (room_id, period)      -> no overlapping active bookings, ever
  2. SELECT ... FOR SHARE on the room             -> room cannot be deactivated mid-booking
  3. SELECT ... FOR UPDATE on the user row        -> per-user quota cannot be raced by parallel requests
  4. SELECT ... FOR UPDATE on the booking row     -> cancel / check-in / no-show cannot interleave
  5. Idempotency key claimed in the same transaction -> safe client retries
"""
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import cache, clock, idempotency
from app.config import settings
from app.db import SessionLocal
from app.deps import CurrentUser
from app.errors import DomainError, not_found
from app.models import ACTIVE_STATUSES, Booking, BookingEvent, Notification, Room, User
from app.schemas import BlockIn, BookingIn, BookingOut
from app.services import rules

EXCLUSION_VIOLATION = "23P01"


def _dump(booking: Booking) -> dict:
    return BookingOut.model_validate(booking).model_dump(mode="json")


def _event(session: Session, booking: Booking, actor_id: int | None, old: str | None, reason: str | None = None):
    session.add(
        BookingEvent(booking_id=booking.id, actor_id=actor_id, from_status=old, to_status=booking.status, reason=reason)
    )


def _notify(session: Session, user_id: int, booking: Booking, type_: str, message: str):
    session.add(Notification(user_id=user_id, booking_id=booking.id, type=type_, message=message))


def _local(dt: datetime) -> str:
    return dt.astimezone(settings.timezone).strftime("%d.%m %H:%M")


def _insert_booking(session: Session, booking: Booking) -> None:
    session.add(booking)
    try:
        session.flush()
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == EXCLUSION_VIOLATION:
            raise DomainError(409, "SLOT_TAKEN", "The room is already booked for an overlapping period")
        raise


# ---------- create ----------

def create_booking(user: CurrentUser, data: BookingIn, key: str) -> tuple[int, dict]:
    endpoint = "POST /bookings"
    payload = data.model_dump(mode="json")
    with SessionLocal.begin() as session:
        replay = idempotency.claim(session, user.id, key, endpoint, payload)
        if replay is not None:
            return replay

        now = clock.now()
        rules.validate_booking_period(data.starts_at, data.ends_at, now, settings)

        room = session.scalar(select(Room).where(Room.id == data.room_id).with_for_update(read=True))
        if room is None:
            raise not_found("Room")
        if not room.is_active:
            raise DomainError(409, "ROOM_INACTIVE", "Room is not available for booking")
        rules.check_capacity(data.attendees, room.capacity)

        if not user.is_admin:
            # Serialize this user's concurrent requests, then count. Without the lock two parallel
            # requests could both see "2 active" and both insert, ending with 4 > limit 3.
            # FOR NO KEY UPDATE, not FOR UPDATE: the idempotency_keys INSERT above already took
            # FOR KEY SHARE on this row (foreign key check). FOR UPDATE conflicts with KEY SHARE, so two
            # parallel requests would each wait for the other = deadlock (found by test_concurrency).
            # NO KEY UPDATE still serializes quota checks but is compatible with FK key-share locks.
            session.execute(select(User.id).where(User.id == user.id).with_for_update(key_share=True))
            active = session.scalar(
                select(func.count())
                .select_from(Booking)
                .where(
                    Booking.user_id == user.id,
                    Booking.kind == "regular",
                    Booking.status.in_(ACTIVE_STATUSES),
                    Booking.ends_at > now,
                )
            )
            if active >= settings.max_active_bookings:
                raise DomainError(
                    409, "QUOTA_EXCEEDED", f"At most {settings.max_active_bookings} upcoming bookings per user"
                )

        booking = Booking(
            room_id=room.id,
            user_id=user.id,
            kind="regular",
            title=data.title,
            attendees=data.attendees,
            starts_at=data.starts_at,
            ends_at=data.ends_at,
            status="confirmed",
        )
        _insert_booking(session, booking)
        _event(session, booking, user.id, None)
        _notify(
            session,
            user.id,
            booking,
            "booking_confirmed",
            f"Room {room.building.code}-{room.number} booked {_local(booking.starts_at)}-{_local(booking.ends_at)}",
        )
        session.refresh(booking)
        body = _dump(booking)
        idempotency.store(session, user.id, key, 201, body)

    cache.invalidate_room(data.room_id)  # after COMMIT only
    return 201, body


# ---------- read ----------

def _visible_booking(session: Session, user: CurrentUser, booking_id: int, lock: bool = False) -> Booking:
    stmt = select(Booking).where(Booking.id == booking_id)
    if lock:
        stmt = stmt.with_for_update(of=Booking, key_share=True)  # FOR NO KEY UPDATE
    booking = session.scalar(stmt)
    # Someone else's booking looks exactly like a missing one (no ID enumeration).
    if booking is None or (booking.user_id != user.id and not user.is_admin):
        raise not_found("Booking")
    return booking


def get_booking(session: Session, user: CurrentUser, booking_id: int) -> dict:
    return _dump(_visible_booking(session, user, booking_id))


def list_user_bookings(
    session: Session, user: CurrentUser, status: str | None, upcoming: bool, limit: int, offset: int
) -> list[dict]:
    stmt = select(Booking).where(Booking.user_id == user.id)
    if status:
        stmt = stmt.where(Booking.status == status)
    if upcoming:
        stmt = stmt.where(Booking.ends_at > clock.now())
    stmt = stmt.order_by(Booking.starts_at.desc()).limit(limit).offset(offset)
    return [_dump(b) for b in session.scalars(stmt)]


def list_all_bookings(
    session: Session, room_id: int | None, status: str | None, day: date | None, limit: int, offset: int
) -> list[dict]:
    stmt = select(Booking)
    if room_id is not None:
        stmt = stmt.where(Booking.room_id == room_id)
    if status:
        stmt = stmt.where(Booking.status == status)
    if day is not None:
        opens, closes = rules.day_opening_hours(day, settings)
        start = opens.replace(hour=0)
        stmt = stmt.where(Booking.starts_at >= start, Booking.starts_at < start + timedelta(days=1))
    stmt = stmt.order_by(Booking.starts_at).limit(limit).offset(offset)
    return [_dump(b) for b in session.scalars(stmt)]


# ---------- state transitions ----------

def cancel_booking(user: CurrentUser, booking_id: int) -> dict:
    with SessionLocal.begin() as session:
        booking = _visible_booking(session, user, booking_id, lock=True)
        decision = rules.cancellation_decision(booking.status, booking.starts_at, clock.now(), user.is_admin, settings)
        if decision == "noop":
            return _dump(booking)  # cancelling twice is safe: same answer
        old = booking.status
        booking.status = "cancelled"
        booking.cancelled_at = clock.now()
        session.flush()
        _event(session, booking, user.id, old, "cancelled by admin" if booking.user_id != user.id else None)
        if booking.user_id != user.id:
            _notify(session, booking.user_id, booking, "booking_cancelled", f"Your booking #{booking.id} was cancelled by an administrator")
        session.refresh(booking)
        body = _dump(booking)
        room_id = booking.room_id
    cache.invalidate_room(room_id)
    return body


def check_in(user: CurrentUser, booking_id: int) -> dict:
    with SessionLocal.begin() as session:
        booking = _visible_booking(session, user, booking_id, lock=True)
        if booking.user_id != user.id:
            raise DomainError(403, "NOT_OWNER", "Only the person who booked can check in")
        decision = rules.check_in_decision(booking.status, booking.starts_at, booking.ends_at, clock.now(), settings)
        if decision == "noop":
            return _dump(booking)
        booking.status = "checked_in"
        booking.checked_in_at = clock.now()
        session.flush()
        _event(session, booking, user.id, "confirmed")
        session.refresh(booking)
        return _dump(booking)


# ---------- admin maintenance blocks ----------

def create_block(admin: CurrentUser, room_id: int, data: BlockIn, key: str) -> tuple[int, dict]:
    endpoint = f"POST /admin/rooms/{room_id}/blocks"
    with SessionLocal.begin() as session:
        replay = idempotency.claim(session, admin.id, key, endpoint, data.model_dump(mode="json"))
        if replay is not None:
            return replay
        rules.validate_block_period(data.starts_at, data.ends_at, clock.now())

        # Exclusive room lock: conflicts with FOR SHARE taken by create_booking, so no new user
        # booking can slip in between "cancel overlapping" and "insert block".
        room = session.scalar(select(Room).where(Room.id == room_id).with_for_update())
        if room is None:
            raise not_found("Room")

        overlap = func.tstzrange(Booking.starts_at, Booking.ends_at, "[)").op("&&")(
            func.tstzrange(data.starts_at, data.ends_at, "[)")
        )
        conflicts = list(
            session.scalars(
                select(Booking)
                .where(Booking.room_id == room_id, Booking.status.in_(ACTIVE_STATUSES), overlap)
                .order_by(Booking.id)
                .with_for_update(of=Booking, key_share=True)
            )
        )
        if conflicts and not data.force:
            ids = ", ".join(str(b.id) for b in conflicts)
            raise DomainError(409, "BLOCK_CONFLICT", f"Overlapping bookings: {ids}. Retry with force=true to cancel them")

        cancelled = []
        for b in conflicts:
            old = b.status
            b.status = "cancelled"
            b.cancelled_at = clock.now()
            session.flush()
            _event(session, b, admin.id, old, f"maintenance: {data.title}")
            _notify(session, b.user_id, b, "booking_cancelled", f"Booking #{b.id} cancelled: room closed for maintenance ({data.title})")
            cancelled.append(b.id)

        block = Booking(
            room_id=room_id,
            user_id=admin.id,
            kind="maintenance",
            title=data.title,
            attendees=1,
            starts_at=data.starts_at,
            ends_at=data.ends_at,
            status="confirmed",
        )
        _insert_booking(session, block)
        _event(session, block, admin.id, None, "maintenance block")
        session.refresh(block)
        body = {"block": _dump(block), "cancelled_booking_ids": cancelled}
        idempotency.store(session, admin.id, key, 201, body)

    cache.invalidate_room(room_id)
    return 201, body


# ---------- admin stats ----------

def stats_for_day(session: Session, day: date) -> dict:
    opens, closes = rules.day_opening_hours(day, settings)
    day_start = opens.replace(hour=0)
    in_day = (Booking.starts_at >= day_start, Booking.starts_at < day_start + timedelta(days=1), Booking.kind == "regular")
    by_status = dict(session.execute(select(Booking.status, func.count()).where(*in_day).group_by(Booking.status)).all())
    booked_seconds = session.scalar(
        select(func.coalesce(func.sum(func.extract("epoch", Booking.ends_at - Booking.starts_at)), 0)).where(
            *in_day, Booking.status.in_(ACTIVE_STATUSES)
        )
    )
    active_rooms = session.scalar(select(func.count()).select_from(Room).where(Room.is_active.is_(True)))
    capacity_hours = active_rooms * (closes - opens).total_seconds() / 3600
    booked_hours = float(booked_seconds) / 3600
    finished = sum(by_status.get(s, 0) for s in ("checked_in", "no_show"))
    return {
        "date": day,
        "bookings_by_status": by_status,
        "booked_hours": round(booked_hours, 2),
        "open_hours_capacity": round(capacity_hours, 2),
        "utilization_percent": round(100 * booked_hours / capacity_hours, 1) if capacity_hours else 0.0,
        "no_show_rate_percent": round(100 * by_status.get("no_show", 0) / finished, 1) if finished else 0.0,
    }
