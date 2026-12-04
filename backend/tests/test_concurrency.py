"""Concurrency tests: many threads, each with its own DB connection, hit the service layer at the
same moment (threading.Barrier). These prove the guarantees hold under real races, not just sequentially."""
import threading
from collections import Counter
from datetime import datetime

from sqlalchemy import func, select

from app.db import SessionLocal
from app.deps import CurrentUser
from app.errors import DomainError
from app.models import Booking, Notification
from app.schemas import BlockIn, BookingIn
from app.services import bookings, jobs
from tests.conftest import at, make_user


def run_parallel(fn, args_list):
    barrier = threading.Barrier(len(args_list))
    results = [None] * len(args_list)

    def worker(i, args):
        barrier.wait()
        try:
            results[i] = ("ok", fn(*args))
        except DomainError as exc:
            results[i] = ("err", exc.code)
        except Exception as exc:  # pragma: no cover - would be a bug
            results[i] = ("crash", repr(exc))

    threads = [threading.Thread(target=worker, args=(i, a)) for i, a in enumerate(args_list)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def data(room_id, start="10:00", end="11:00") -> BookingIn:
    return BookingIn(room_id=room_id, title="Race", attendees=2,
                     starts_at=datetime.fromisoformat(at(start)), ends_at=datetime.fromisoformat(at(end)))


def active_bookings(room_id) -> int:
    with SessionLocal() as s:
        return s.scalar(select(func.count()).select_from(Booking).where(
            Booking.room_id == room_id, Booking.status.in_(("confirmed", "checked_in"))))


def test_25_users_race_for_one_slot_exactly_one_wins(campus):
    users = [make_user(f"racer{i}@campus.kz") for i in range(25)]
    args = [(CurrentUser(u["id"], "user"), data(campus["small"]), f"race-key-{i}") for i, u in enumerate(users)]
    results = run_parallel(bookings.create_booking, args)
    outcome = Counter(r[0] if r[0] != "err" else r[1] for r in results)
    assert outcome == {"ok": 1, "SLOT_TAKEN": 24}
    assert active_bookings(campus["small"]) == 1


def test_partially_overlapping_race(campus):
    """Different but overlapping windows: the constraint still admits a non-overlapping set only."""
    windows = [("10:00", "11:00"), ("10:30", "11:30"), ("11:00", "12:00"), ("09:30", "10:30"), ("11:30", "12:30")]
    users = [make_user(f"w{i}@campus.kz") for i in range(len(windows))]
    args = [(CurrentUser(u["id"], "user"), data(campus["small"], s, e), f"win-key-{i}")
            for i, (u, (s, e)) in enumerate(zip(users, windows))]
    run_parallel(bookings.create_booking, args)
    with SessionLocal() as s:
        rows = s.execute(select(Booking.starts_at, Booking.ends_at).where(Booking.room_id == campus["small"])
                         .order_by(Booking.starts_at)).all()
    for (s1, e1), (s2, e2) in zip(rows, rows[1:]):
        assert e1 <= s2, "two active bookings overlap"
    assert len(rows) >= 2


def test_same_user_parallel_requests_cannot_exceed_quota(campus):
    user = make_user("greedy@campus.kz")
    me = CurrentUser(user["id"], "user")
    slots = [("08:00", "09:00"), ("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00"),
             ("12:00", "13:00"), ("13:00", "14:00"), ("14:00", "15:00"), ("15:00", "16:00")]
    args = [(me, data(campus["large"], s, e), f"quota-key-{i}") for i, (s, e) in enumerate(slots)]
    results = run_parallel(bookings.create_booking, args)
    outcome = Counter(r[0] if r[0] != "err" else r[1] for r in results)
    assert outcome == {"ok": 3, "QUOTA_EXCEEDED": 5}


def test_parallel_retries_with_same_key_create_one_booking(campus):
    user = make_user("retry@campus.kz")
    me = CurrentUser(user["id"], "user")
    args = [(me, data(campus["small"]), "one-key-many-retries")] * 10
    results = run_parallel(bookings.create_booking, args)
    assert all(r[0] == "ok" for r in results)
    ids = {r[1][1]["id"] for r in results}
    assert len(ids) == 1
    assert active_bookings(campus["small"]) == 1


def test_parallel_cancel_is_safe(campus):
    user = make_user("cancel@campus.kz")
    me = CurrentUser(user["id"], "user")
    _, body = bookings.create_booking(me, data(campus["small"]), "cancel-race-key")
    results = run_parallel(bookings.cancel_booking, [(me, body["id"])] * 8)
    assert all(r[0] == "ok" and r[1]["status"] == "cancelled" for r in results)
    with SessionLocal() as s:
        # Exactly one transition was recorded, not eight.
        from app.models import BookingEvent
        events = s.scalars(select(BookingEvent.to_status).where(BookingEvent.booking_id == body["id"])).all()
    assert sorted(events) == ["cancelled", "confirmed"]


def test_block_and_bookings_race_never_overlap(campus):
    admin = make_user("blocker@campus.kz", role="admin")
    users = [make_user(f"b{i}@campus.kz") for i in range(6)]
    blk = BlockIn(title="Repair", starts_at=datetime.fromisoformat(at("09:00")),
                  ends_at=datetime.fromisoformat(at("13:00")), force=True)
    calls = [(bookings.create_block, (CurrentUser(admin["id"], "admin"), campus["small"], blk, "block-race-key"))]
    calls += [(bookings.create_booking, (CurrentUser(u["id"], "user"), data(campus["small"], f"{9 + i:02d}:00", f"{10 + i:02d}:00"), f"br-{i}"))
              for i, u in enumerate(users[:4])]
    run_parallel(lambda f, a: f(*a), calls)
    with SessionLocal() as s:
        active = s.execute(select(Booking.kind).where(Booking.room_id == campus["small"],
                                                      Booking.status.in_(("confirmed", "checked_in")))).scalars().all()
    # Whatever the interleaving, the maintenance block exists and nothing active overlaps it.
    assert active == ["maintenance"]


def test_two_workers_release_each_no_show_once(campus, frozen):
    users = [make_user(f"ns{i}@campus.kz") for i in range(20)]
    for i, u in enumerate(users):
        room = campus["small"] if i % 2 else campus["large"]
        hour = 9 + i // 2
        bookings.create_booking(CurrentUser(u["id"], "user"), data(room, f"{hour:02d}:00", f"{hour:02d}:30"), f"ns-{i}")
    frozen(datetime.fromisoformat(at("23:00")))
    results = run_parallel(jobs.release_no_shows, [(5,), (5,), (5,), (5,)] * 2)
    released = [bid for r in results for bid in r[1]]
    assert len(released) == len(set(released)) == 20
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Notification).where(Notification.type == "booking_no_show")) == 20
