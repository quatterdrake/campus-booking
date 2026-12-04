"""Unit tests: pure business rules, no database."""
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.errors import DomainError
from app.services import rules

S = Settings()
NOW = datetime(2026, 3, 4, 4, 0, tzinfo=timezone.utc)  # 09:00 Almaty
ALMATY = S.timezone


def local(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=ALMATY)


def code_of(fn, *args) -> str:
    with pytest.raises(DomainError) as exc:
        fn(*args)
    return exc.value.code


def test_valid_booking_passes():
    rules.validate_booking_period(local(5, 10), local(5, 11, 30), NOW, S)


@pytest.mark.parametrize(
    "start,end,code",
    [
        (local(5, 11), local(5, 10), "INVALID_PERIOD"),
        (local(5, 11), local(5, 11), "INVALID_PERIOD"),
        (local(5, 10, 5), local(5, 11), "NOT_ALIGNED"),
        (local(5, 10), local(5, 10, 15), "TOO_SHORT"),
        (local(5, 10), local(5, 13, 15), "TOO_LONG"),
        (local(4, 8), local(4, 9), "IN_PAST"),
        (local(4, 9), local(4, 10), "IN_PAST"),  # starts exactly now
        (local(19, 10), local(19, 11), "TOO_FAR_AHEAD"),
        (local(5, 7, 30), local(5, 8, 30), "OUTSIDE_HOURS"),
        (local(5, 21, 30), local(5, 22, 30), "OUTSIDE_HOURS"),
    ],
)
def test_booking_period_violations(start, end, code):
    assert code_of(rules.validate_booking_period, start, end, NOW, S) == code


def test_booking_ending_exactly_at_closing_is_allowed():
    rules.validate_booking_period(local(5, 21), local(5, 22), NOW, S)


def test_booking_period_accepts_other_offsets():
    # 05:00 UTC == 10:00 Almaty: the client may send any offset.
    start = datetime(2026, 3, 5, 5, 0, tzinfo=timezone.utc)
    rules.validate_booking_period(start, start + timedelta(hours=1), NOW, S)


def test_day_opening_hours_are_campus_local():
    opens, closes = rules.day_opening_hours(local(5, 0).date(), S)
    assert opens.utcoffset() == timedelta(hours=5)
    assert (opens.hour, closes.hour) == (8, 22)


def test_capacity():
    rules.check_capacity(10, 10)
    assert code_of(rules.check_capacity, 11, 10) == "OVER_CAPACITY"


@pytest.mark.parametrize(
    "start,end,code",
    [
        (local(5, 12), local(5, 10), "INVALID_PERIOD"),
        (local(3, 10), local(4, 8), "IN_PAST"),
        (local(5, 0), local(13, 0), "TOO_LONG"),
    ],
)
def test_block_period_violations(start, end, code):
    assert code_of(rules.validate_block_period, start, end, NOW) == code


def test_block_may_start_in_past_if_it_ends_in_future():
    rules.validate_block_period(local(4, 8), local(4, 18), NOW)


# ---------- cancellation policy ----------

def test_owner_can_cancel_before_deadline():
    assert rules.cancellation_decision("confirmed", local(4, 9, 31), NOW, False, S) == "cancel"


def test_owner_cannot_cancel_after_deadline():
    assert code_of(rules.cancellation_decision, "confirmed", local(4, 9, 29), NOW, False, S) == "CANCEL_DEADLINE_PASSED"


def test_admin_ignores_deadline_and_can_cancel_checked_in():
    assert rules.cancellation_decision("confirmed", local(4, 9, 5), NOW, True, S) == "cancel"
    assert rules.cancellation_decision("checked_in", local(4, 8), NOW, True, S) == "cancel"


def test_cancel_is_idempotent_and_terminal_states_are_protected():
    assert rules.cancellation_decision("cancelled", local(5, 10), NOW, False, S) == "noop"
    assert code_of(rules.cancellation_decision, "no_show", local(5, 10), NOW, True, S) == "INVALID_STATE"
    assert code_of(rules.cancellation_decision, "checked_in", local(5, 10), NOW, False, S) == "INVALID_STATE"


# ---------- check-in window ----------

@pytest.mark.parametrize(
    "minutes_from_start,expected",
    [(-10, "check_in"), (0, "check_in"), (15, "check_in")],
)
def test_check_in_window_open(minutes_from_start, expected):
    start = NOW - timedelta(minutes=minutes_from_start)
    assert rules.check_in_decision("confirmed", start, start + timedelta(hours=1), NOW, S) == expected


@pytest.mark.parametrize("minutes_from_start,code", [(-11, "TOO_EARLY"), (16, "TOO_LATE")])
def test_check_in_window_closed(minutes_from_start, code):
    start = NOW - timedelta(minutes=minutes_from_start)
    assert code_of(rules.check_in_decision, "confirmed", start, start + timedelta(hours=1), NOW, S) == code


def test_check_in_never_after_end_of_short_booking():
    start = NOW - timedelta(minutes=14)
    assert code_of(rules.check_in_decision, "confirmed", start, NOW - timedelta(minutes=1), NOW, S) == "TOO_LATE"


def test_check_in_states():
    assert rules.check_in_decision("checked_in", NOW, NOW + timedelta(hours=1), NOW, S) == "noop"
    assert code_of(rules.check_in_decision, "cancelled", NOW, NOW + timedelta(hours=1), NOW, S) == "INVALID_STATE"


def test_no_show_cutoff():
    assert rules.no_show_cutoff(NOW, S) == NOW - timedelta(minutes=15)
