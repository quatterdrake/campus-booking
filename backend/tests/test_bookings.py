"""Integration: booking lifecycle through the HTTP API against real PostgreSQL."""
from datetime import datetime, timezone

import pytest

from tests.conftest import booking_body, idem


def book(client, actor, room, start="10:00", end="11:00", key=None, **extra):
    key = key or f"k-{room}-{start}-{end}-{actor['id']}"
    return client.post("/bookings", json=booking_body(room, start, end, **extra), headers=idem(actor["headers"], key))


def test_create_booking(client, user, campus):
    r = book(client, user, campus["small"])
    assert r.status_code == 201
    b = r.json()
    assert b["status"] == "confirmed" and b["kind"] == "regular" and b["user_id"] == user["id"]


def test_overlap_is_rejected_but_back_to_back_is_fine(client, user, other_user, campus):
    assert book(client, user, campus["small"], "10:00", "11:00").status_code == 201
    r = book(client, other_user, campus["small"], "10:30", "11:30")
    assert r.status_code == 409 and r.json()["code"] == "SLOT_TAKEN"
    assert book(client, other_user, campus["small"], "11:00", "12:00").status_code == 201
    assert book(client, other_user, campus["large"], "10:30", "11:30").status_code == 201  # other room


@pytest.mark.parametrize(
    "room_key,extra,status,code",
    [
        ("small", {"attendees": 11}, 422, "OVER_CAPACITY"),
        ("inactive", {}, 409, "ROOM_INACTIVE"),
    ],
)
def test_room_constraints(client, user, campus, room_key, extra, status, code):
    r = book(client, user, campus[room_key], **extra)
    assert r.status_code == status and r.json()["code"] == code


def test_unknown_room(client, user, campus):
    assert book(client, user, 999).status_code == 404


def test_business_rule_violation_returns_422_with_code(client, user, campus):
    r = book(client, user, campus["small"], "07:00", "08:00")
    assert r.status_code == 422 and r.json()["code"] == "OUTSIDE_HOURS"


def test_input_validation(client, user, campus):
    h = idem(user["headers"], "k-validation")
    body = booking_body(campus["small"])
    assert client.post("/bookings", json={**body, "starts_at": "2026-03-05T10:00:00"}, headers=h).status_code == 422  # naive time
    assert client.post("/bookings", json={**body, "hacker": 1}, headers=h).status_code == 422
    assert client.post("/bookings", json={**body, "title": "x"}, headers=h).status_code == 422
    assert client.post("/bookings", json=body, headers=user["headers"]).status_code == 422  # no Idempotency-Key
    assert client.post("/bookings", json=body, headers=idem(user["headers"], "bad key!")).status_code == 422


def test_quota_per_user_and_admin_exempt(client, user, admin, campus):
    for i, (s, e) in enumerate([("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00")]):
        assert book(client, user, campus["small"], s, e).status_code == 201, i
    r = book(client, user, campus["small"], "12:00", "13:00")
    assert r.status_code == 409 and r.json()["code"] == "QUOTA_EXCEEDED"
    for s, e in [("13:00", "14:00"), ("14:00", "15:00"), ("15:00", "16:00"), ("16:00", "17:00")]:
        assert book(client, admin, campus["small"], s, e).status_code == 201


def test_cancelled_booking_frees_quota_and_slot(client, user, other_user, campus):
    ids = [book(client, user, campus["small"], s, e).json()["id"]
           for s, e in [("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00")]]
    assert client.post(f"/bookings/{ids[1]}/cancel", headers=user["headers"]).json()["status"] == "cancelled"
    assert book(client, user, campus["large"], "12:00", "13:00").status_code == 201
    assert book(client, other_user, campus["small"], "10:00", "11:00").status_code == 201


def test_cancel_rules(client, user, other_user, admin, campus, frozen):
    bid = book(client, user, campus["small"]).json()["id"]
    assert client.post(f"/bookings/{bid}/cancel", headers=other_user["headers"]).status_code == 404

    frozen(datetime(2026, 3, 5, 4, 40, tzinfo=timezone.utc))  # 09:40 local, start at 10:00 → deadline passed
    r = client.post(f"/bookings/{bid}/cancel", headers=user["headers"])
    assert r.status_code == 409 and r.json()["code"] == "CANCEL_DEADLINE_PASSED"

    r = client.post(f"/bookings/{bid}/cancel", headers=admin["headers"])  # admin may
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    again = client.post(f"/bookings/{bid}/cancel", headers=admin["headers"])
    assert again.status_code == 200 and again.json()["cancelled_at"] == r.json()["cancelled_at"]  # idempotent

    notes = client.get("/notifications/me", headers=user["headers"]).json()
    assert [n["type"] for n in notes] == ["booking_cancelled", "booking_confirmed"]


def test_check_in_flow(client, user, other_user, campus, frozen):
    bid = book(client, user, campus["small"]).json()["id"]
    r = client.post(f"/bookings/{bid}/check-in", headers=user["headers"])
    assert r.status_code == 409 and r.json()["code"] == "TOO_EARLY"

    frozen(datetime(2026, 3, 5, 5, 5, tzinfo=timezone.utc))  # 10:05 local
    assert client.post(f"/bookings/{bid}/check-in", headers=other_user["headers"]).status_code == 404
    r = client.post(f"/bookings/{bid}/check-in", headers=user["headers"])
    assert r.status_code == 200 and r.json()["status"] == "checked_in"
    assert client.post(f"/bookings/{bid}/check-in", headers=user["headers"]).status_code == 200  # idempotent
    r = client.post(f"/bookings/{bid}/cancel", headers=user["headers"])
    assert r.status_code == 409 and r.json()["code"] == "INVALID_STATE"


def test_admin_cannot_check_in_for_user(client, user, admin, campus, frozen):
    bid = book(client, user, campus["small"]).json()["id"]
    frozen(datetime(2026, 3, 5, 5, 0, tzinfo=timezone.utc))
    r = client.post(f"/bookings/{bid}/check-in", headers=admin["headers"])
    assert r.status_code == 403 and r.json()["code"] == "NOT_OWNER"


def test_read_endpoints(client, user, other_user, admin, campus):
    bid = book(client, user, campus["small"]).json()["id"]
    book(client, other_user, campus["large"])
    assert client.get(f"/bookings/{bid}", headers=user["headers"]).status_code == 200
    assert client.get(f"/bookings/{bid}", headers=other_user["headers"]).status_code == 404
    assert client.get(f"/bookings/{bid}", headers=admin["headers"]).status_code == 200

    mine = client.get("/bookings/me?upcoming=true&status=confirmed", headers=user["headers"]).json()
    assert [b["id"] for b in mine] == [bid]

    everything = client.get("/admin/bookings?date=2026-03-05", headers=admin["headers"]).json()
    assert len(everything) == 2
    only_small = client.get(f"/admin/bookings?room_id={campus['small']}&status=confirmed", headers=admin["headers"]).json()
    assert [b["id"] for b in only_small] == [bid]
    assert client.get("/admin/bookings", headers=user["headers"]).status_code == 403


def test_stats(client, user, other_user, admin, campus, frozen):
    a = book(client, user, campus["small"], "10:00", "12:00").json()["id"]
    book(client, other_user, campus["large"], "10:00", "11:00")
    frozen(datetime(2026, 3, 5, 5, 0, tzinfo=timezone.utc))
    client.post(f"/bookings/{a}/check-in", headers=user["headers"])
    s = client.get("/admin/stats?date=2026-03-05", headers=admin["headers"]).json()
    assert s["bookings_by_status"] == {"checked_in": 1, "confirmed": 1}
    assert s["booked_hours"] == 3.0
    assert s["open_hours_capacity"] == 28.0  # 2 active rooms x 14 h
    assert s["utilization_percent"] == pytest.approx(10.7)
    assert client.get("/admin/stats", headers=admin["headers"]).json()["date"] == "2026-03-05"  # default: today
    assert client.get("/admin/stats?date=2026-03-06", headers=admin["headers"]).json()["booked_hours"] == 0


# ---------- maintenance blocks ----------

def block(client, admin, room, start, end, force=False, key="blk-0001"):
    body = {"title": "Projector repair", "starts_at": f"2026-03-05T{start}:00+05:00",
            "ends_at": f"2026-03-05T{end}:00+05:00", "force": force}
    return client.post(f"/admin/rooms/{room}/blocks", json=body, headers=idem(admin["headers"], key))


def test_block_conflict_then_force(client, user, admin, campus):
    bid = book(client, user, campus["small"]).json()["id"]
    r = block(client, admin, campus["small"], "09:00", "12:00")
    assert r.status_code == 409 and r.json()["code"] == "BLOCK_CONFLICT"

    r = block(client, admin, campus["small"], "09:00", "12:00", force=True, key="blk-0002")
    assert r.status_code == 201
    assert r.json()["cancelled_booking_ids"] == [bid] and r.json()["block"]["kind"] == "maintenance"
    assert client.get(f"/bookings/{bid}", headers=user["headers"]).json()["status"] == "cancelled"
    assert book(client, user, campus["small"], "11:00", "12:00").json()["code"] == "SLOT_TAKEN"

    replay = block(client, admin, campus["small"], "09:00", "12:00", force=True, key="blk-0002")
    assert replay.status_code == 201 and replay.json() == r.json()


def test_block_validation(client, admin, campus):
    assert block(client, admin, 999, "09:00", "10:00").status_code == 404
    assert block(client, admin, campus["small"], "10:00", "09:00").json()["code"] == "INVALID_PERIOD"
