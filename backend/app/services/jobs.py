"""Background jobs run by app.worker. Each job is one short transaction over a bounded batch.

FOR UPDATE SKIP LOCKED makes them safe to run in several worker replicas at once:
each replica claims a disjoint set of rows, nobody waits, nothing is processed twice.
"""
import logging
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import cache, clock
from app.config import settings
from app.db import SessionLocal
from app.models import Booking, BookingEvent, IdempotencyKey, Notification, User
from app.services import rules

log = logging.getLogger("app.jobs")

MAX_DELIVERY_ATTEMPTS = 5


def release_no_shows(batch_size: int = 100) -> list[int]:
    """Confirmed bookings nobody checked into within the grace period become no_show.
    The exclusion constraint only covers active statuses, so the rest of the slot frees up."""
    cutoff = rules.no_show_cutoff(clock.now(), settings)
    with SessionLocal.begin() as session:
        rows = list(
            session.scalars(
                select(Booking)
                .where(Booking.status == "confirmed", Booking.kind == "regular", Booking.starts_at < cutoff)
                .order_by(Booking.starts_at)
                .limit(batch_size)
                .with_for_update(skip_locked=True, of=Booking, key_share=True)
            )
        )
        for b in rows:
            b.status = "no_show"
            session.add(BookingEvent(booking_id=b.id, actor_id=None, from_status="confirmed", to_status="no_show",
                                     reason="no check-in within grace period"))
            session.add(Notification(user_id=b.user_id, booking_id=b.id, type="booking_no_show",
                                     message=f"Booking #{b.id} was released: no check-in within "
                                             f"{settings.checkin_grace_minutes} minutes"))
        released = [(b.id, b.room_id) for b in rows]
    for room_id in {room for _, room in released}:
        cache.invalidate_room(room_id)
    if released:
        log.info("released %d no-show bookings: %s", len(released), [b for b, _ in released])
    return [b for b, _ in released]


def deliver(session: Session, n: Notification) -> None:
    """Delivery channel stub (e-mail/SMS/push would go here). Must be idempotent on the receiver side:
    the outbox gives at-least-once delivery, so a crash after sending and before COMMIT re-sends."""
    email = session.scalar(select(User.email).where(User.id == n.user_id))
    log.info("notify %s [%s]: %s", email, n.type, n.message)


def dispatch_notifications(batch_size: int = 100) -> int:
    with SessionLocal.begin() as session:
        pending = list(
            session.scalars(
                select(Notification)
                .where(Notification.status == "pending")
                .order_by(Notification.created_at)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
            )
        )
        sent = 0
        for n in pending:
            n.attempts += 1
            try:
                deliver(session, n)
            except Exception:  # one bad message must not block the batch
                log.exception("delivery of notification %s failed", n.id)
                if n.attempts >= MAX_DELIVERY_ATTEMPTS:
                    n.status = "failed"
                continue
            n.status = "sent"
            n.sent_at = clock.now()
            sent += 1
        return sent


def purge_idempotency_keys() -> int:
    cutoff = clock.now() - timedelta(hours=settings.idempotency_ttl_hours)
    with SessionLocal.begin() as session:
        result = session.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < cutoff))
        return result.rowcount
