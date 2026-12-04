"""Integration: catalog endpoints, room search, schedule cache."""
from tests.conftest import at, booking_body, idem


def test_list_buildings(client, user, campus):
    r = client.get("/buildings", headers=user["headers"])
    assert r.status_code == 200 and [b["code"] for b in r.json()] == ["MAIN"]


def test_search_excludes_inactive_and_filters(client, user, campus):
    h = user["headers"]
    ids = lambda r: [x["id"] for x in r.json()]  # noqa: E731
    assert ids(client.get("/rooms", headers=h)) == [campus["small"], campus["large"]]
    assert ids(client.get("/rooms?min_capacity=20", headers=h)) == [campus["large"]]
    assert ids(client.get("/rooms?equipment=pc", headers=h)) == [campus["large"]]
    assert ids(client.get("/rooms?equipment=projector&equipment=pc", headers=h)) == [campus["large"]]
    assert ids(client.get(f"/rooms?building_id={campus['building_id']}&limit=1&offset=1", headers=h)) == [campus["large"]]


def test_search_free_window_uses_overlap(client, user, campus):
    h = user["headers"]
    client.post("/bookings", json=booking_body(campus["small"], "10:00", "11:00"), headers=idem(h, "k-search-1"))
    def free(a, b):
        r = client.get("/rooms", params={"free_from": at(a), "free_to": at(b)}, headers=h)
        return [x["id"] for x in r.json()]
    assert free("10:30", "11:30") == [campus["large"]]
    assert free("11:00", "12:00") == [campus["small"], campus["large"]]  # half-open range: back-to-back is free
    r = client.get("/rooms", params={"free_from": at("12:00"), "free_to": at("11:00")}, headers=h)
    assert r.status_code == 422


def test_room_details_and_404(client, user, campus):
    r = client.get(f"/rooms/{campus['large']}", headers=user["headers"])
    assert r.json()["equipment"] == {"projector": 1, "pc": 25}
    assert client.get("/rooms/9999", headers=user["headers"]).status_code == 404


def test_schedule_is_cached_and_invalidated_on_write(client, user, campus):
    h, room = user["headers"], campus["small"]
    url = f"/rooms/{room}/schedule?date=2026-03-05"
    first = client.get(url, headers=h).json()
    assert first["source"] == "db" and first["busy"] == []
    assert client.get(url, headers=h).json()["source"] == "cache"

    client.post("/bookings", json=booking_body(room), headers=idem(h, "k-sched-1"))
    after = client.get(url, headers=h).json()
    assert after["source"] == "db"  # version bump made the old cache entry unreachable
    assert len(after["busy"]) == 1 and after["open_from"].startswith("2026-03-05T08:00:00+05:00")


def test_schedule_default_day_and_unknown_room(client, user, campus):
    assert client.get(f"/rooms/{campus['small']}/schedule", headers=user["headers"]).json()["date"] == "2026-03-04"
    assert client.get("/rooms/9999/schedule", headers=user["headers"]).status_code == 404


# ---------- admin catalog ----------

def test_admin_creates_building_and_room(client, admin, campus):
    h = admin["headers"]
    assert client.post("/admin/buildings", json={"code": "MAIN", "name": "Dup"}, headers=h).status_code == 409
    assert client.post("/admin/buildings", json={"code": "lower", "name": "Bad code"}, headers=h).status_code == 422

    body = {"building_id": campus["building_id"], "number": "200", "capacity": 30,
            "equipment": [{"code": "projector", "quantity": 2}]}
    r = client.post("/admin/rooms", json=body, headers=h)
    assert r.status_code == 201 and r.json()["equipment"] == {"projector": 2}
    assert client.post("/admin/rooms", json=body, headers=h).status_code == 409

    r = client.post("/admin/rooms", json={**body, "number": "201", "equipment": [{"code": "laser"}]}, headers=h)
    assert r.status_code == 422 and r.json()["code"] == "UNKNOWN_EQUIPMENT"
    r = client.post("/admin/rooms", json={**body, "building_id": 999, "number": "202"}, headers=h)
    assert r.status_code == 404


def test_admin_patch_room(client, admin, user, campus):
    h = admin["headers"]
    r = client.patch(f"/admin/rooms/{campus['small']}", json={"is_active": False, "capacity": 12}, headers=h)
    assert r.status_code == 200 and r.json()["is_active"] is False and r.json()["capacity"] == 12
    assert client.patch("/admin/rooms/999", json={"is_active": True}, headers=h).status_code == 404
    assert client.patch(f"/admin/rooms/{campus['small']}", json={"is_active": True}, headers=user["headers"]).status_code == 403
