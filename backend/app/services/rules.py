"""Pure business rules: no database, no HTTP. Every function takes `now` explicitly,
which makes them deterministic and trivially unit-testable."""
from datetime import date, datetime, time, timedelta

from app.config import Settings
from app.errors import DomainError

MAX_BLOCK_DAYS = 7


def day_opening_hours(day: date, s: Settings) -> tuple[datetime, datetime]:
    """Opening and closing moments of a campus day, as aware datetimes in campus time."""
    opens = datetime.combine(day, time(s.open_hour), tzinfo=s.timezone)
    closes = datetime.combine(day, time(s.close_hour), tzinfo=s.timezone)
    return opens, closes


def validate_booking_period(starts_at: datetime, ends_at: datetime, now: datetime, s: Settings) -> None:
    """Rules for a regular (user) booking. Raises DomainError(422/...) on the first violated rule."""
    if ends_at <= starts_at:
        raise DomainError(422, "INVALID_PERIOD", "ends_at must be after starts_at")

    for moment in (starts_at, ends_at):
        if moment.second or moment.microsecond or moment.minute % s.slot_minutes:
            raise DomainError(
                422, "NOT_ALIGNED", f"Times must be aligned to {s.slot_minutes}-minute slots"
            )

    minutes = (ends_at - starts_at).total_seconds() / 60
    if minutes < s.min_duration_minutes:
        raise DomainError(422, "TOO_SHORT", f"Minimum duration is {s.min_duration_minutes} minutes")
    if minutes > s.max_duration_minutes:
        raise DomainError(422, "TOO_LONG", f"Maximum duration is {s.max_duration_minutes} minutes")

    if starts_at <= now:
        raise DomainError(422, "IN_PAST", "Booking must start in the future")
    if starts_at > now + timedelta(days=s.max_days_ahead):
        raise DomainError(422, "TOO_FAR_AHEAD", f"Bookings open {s.max_days_ahead} days ahead")

    local_start = starts_at.astimezone(s.timezone)
    opens, closes = day_opening_hours(local_start.date(), s)
    if starts_at < opens or ends_at > closes:
        raise DomainError(
            422,
            "OUTSIDE_HOURS",
            f"Rooms are open {s.open_hour:02d}:00-{s.close_hour:02d}:00 ({s.timezone.key})",
        )


def validate_block_period(starts_at: datetime, ends_at: datetime, now: datetime) -> None:
    """Rules for an admin maintenance block: looser than user bookings."""
    if ends_at <= starts_at:
        raise DomainError(422, "INVALID_PERIOD", "ends_at must be after starts_at")
    if ends_at <= now:
        raise DomainError(422, "IN_PAST", "Block must end in the future")
    if ends_at - starts_at > timedelta(days=MAX_BLOCK_DAYS):
        raise DomainError(422, "TOO_LONG", f"A block can last at most {MAX_BLOCK_DAYS} days")


def check_capacity(attendees: int, capacity: int) -> None:
    if attendees > capacity:
        raise DomainError(422, "OVER_CAPACITY", f"Room capacity is {capacity}")


def cancellation_decision(status: str, starts_at: datetime, now: datetime, is_admin: bool, s: Settings) -> str:
    """Returns "cancel" or "noop" (already cancelled → idempotent). Raises when not allowed."""
    if status == "cancelled":
        return "noop"
    if status == "no_show":
        raise DomainError(409, "INVALID_STATE", "A no-show booking cannot be cancelled")
    if status == "checked_in" and not is_admin:
        raise DomainError(409, "INVALID_STATE", "Booking is already in use")
    if not is_admin and now > starts_at - timedelta(minutes=s.cancel_deadline_minutes):
        raise DomainError(
            409,
            "CANCEL_DEADLINE_PASSED",
            f"Cancellation closes {s.cancel_deadline_minutes} minutes before the start",
        )
    return "cancel"


def check_in_decision(status: str, starts_at: datetime, ends_at: datetime, now: datetime, s: Settings) -> str:
    """Returns "check_in" or "noop" (already checked in). Raises outside the check-in window."""
    if status == "checked_in":
        return "noop"
    if status != "confirmed":
        raise DomainError(409, "INVALID_STATE", f"Booking is {status}")
    opens = starts_at - timedelta(minutes=s.checkin_early_minutes)
    closes = min(starts_at + timedelta(minutes=s.checkin_grace_minutes), ends_at)
    if now < opens:
        raise DomainError(409, "TOO_EARLY", f"Check-in opens {s.checkin_early_minutes} minutes before the start")
    if now > closes:
        raise DomainError(409, "TOO_LATE", "Check-in window has closed")
    return "check_in"


def no_show_cutoff(now: datetime, s: Settings) -> datetime:
    """A confirmed booking that started before this moment and has no check-in is a no-show."""
    return now - timedelta(minutes=s.checkin_grace_minutes)
