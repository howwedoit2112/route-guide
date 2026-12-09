"""Task 3 tests: routes / locations / stops CRUD, audit, sync payload.

The `stop` factory fixture only arrives in Task 5, so every stop here is created
inline through the API. Photo rows are inserted directly with the `conn`
fixture because the upload endpoint is Task 5.
"""

from app import logic


def _hdr(user):
    return {"Authorization": f"Bearer {user['token']}"}


def _mk_route(client, admin, code="601-13", name="601-13 Nor-Bert"):
    resp = client.post(
        "/api/routes", json={"code": code, "name": name}, headers=_hdr(admin)
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["route"]


def _mk_location(client, admin, kind, name, **fields):
    body = {"kind": kind, "name": name}
    body.update(fields)
    resp = client.post("/api/locations", json=body, headers=_hdr(admin))
    assert resp.status_code == 201, resp.text
    return resp.json()["location"]


def _mk_stop(client, admin, route_id, location_id, kind, seq, **fields):
    body = {
        "route_id": route_id,
        "seq": seq,
        "kind": kind,
        "location_id": location_id,
    }
    body.update(fields)
    resp = client.post("/api/stops", json=body, headers=_hdr(admin))
    assert resp.status_code == 201, resp.text
    return resp.json()["stop"]


def _full(client, user, code="601-13"):
    resp = client.get(f"/api/routes/{code}/full", headers=_hdr(user))
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_admin_only_creates(client, admin, driver):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(client, admin, route["id"], farm["id"], "pickup", 1)

    resp = client.post(
        "/api/routes", json={"code": "X-1", "name": "X"}, headers=_hdr(driver)
    )
    assert resp.status_code == 403

    resp = client.post(
        "/api/locations", json={"kind": "farm", "name": "X"}, headers=_hdr(driver)
    )
    assert resp.status_code == 403

    resp = client.post(
        "/api/stops",
        json={
            "route_id": route["id"],
            "seq": 2,
            "kind": "pickup",
            "location_id": farm["id"],
        },
        headers=_hdr(driver),
    )
    assert resp.status_code == 403

    resp = client.delete(f"/api/stops/{stop['id']}", headers=_hdr(driver))
    assert resp.status_code == 403

    # None of the rejected calls wrote anything: the stop is still live.
    body = client.get(f"/api/routes/{route['code']}/full", headers=_hdr(admin)).json()
    assert [s["id"] for s in body["stops"]] == [stop["id"]]


def test_driver_can_patch_directions(client, admin, driver, conn):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(client, admin, route["id"], farm["id"], "pickup", 1)

    resp = client.patch(
        f"/api/stops/{stop['id']}",
        json={"directions_text": "Gate code 1234; scales on the left"},
        headers=_hdr(driver),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["stop"]["directions_text"] == "Gate code 1234; scales on the left"

    row = conn.execute(
        "SELECT actor, field FROM audit_log WHERE table_name='stops' AND row_id=?",
        (stop["id"],),
    ).fetchone()
    assert row is not None
    assert row["actor"] == "driver"
    assert row["field"] == "directions_text"


def test_driver_cannot_patch_seq(client, admin, driver):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(client, admin, route["id"], farm["id"], "pickup", 1)

    resp = client.patch(
        f"/api/stops/{stop['id']}", json={"seq": 4}, headers=_hdr(driver)
    )
    assert resp.status_code == 403


def test_driver_cannot_patch_approach(client, admin, driver):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(
        client, admin, route["id"], farm["id"], "pickup", 1, approach="pull-in"
    )

    resp = client.patch(
        f"/api/stops/{stop['id']}", json={"approach": "back-in"}, headers=_hdr(driver)
    )
    assert resp.status_code == 403


def test_admin_can_patch_approach(client, admin, conn):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(
        client, admin, route["id"], farm["id"], "pickup", 1, approach="pull-in"
    )

    resp = client.patch(
        f"/api/stops/{stop['id']}", json={"approach": "back-in"}, headers=_hdr(admin)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["stop"]["approach"] == "back-in"

    row = conn.execute(
        "SELECT old_value, new_value, actor FROM audit_log "
        "WHERE table_name='stops' AND row_id=? AND field='approach'",
        (stop["id"],),
    ).fetchone()
    assert row is not None
    assert row["old_value"] == "pull-in"
    assert row["new_value"] == "back-in"
    assert row["actor"] == "admin"


def test_approach_enum_validated_on_patch(client, admin, conn):
    """MAJOR 1: the ruling's enum-or-NULL arm, PATCH and POST (kills M7)."""
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(
        client, admin, route["id"], farm["id"], "pickup", 1, approach="pull-in"
    )
    url = f"/api/stops/{stop['id']}"

    resp = client.patch(url, json={"approach": "sideways"}, headers=_hdr(admin))
    assert resp.status_code == 400, resp.text
    assert resp.json() == {"error": "invalid_approach"}

    resp = client.patch(url, json={"approach": "drive-through"}, headers=_hdr(admin))
    assert resp.status_code == 200, resp.text
    assert resp.json()["stop"]["approach"] == "drive-through"

    # Explicit null is the importer's "no approach known" and must stay legal.
    resp = client.patch(url, json={"approach": None}, headers=_hdr(admin))
    assert resp.status_code == 200, resp.text
    assert resp.json()["stop"]["approach"] is None

    # ... and the audit row for that clear stores SQL NULL, not the text "None".
    row = conn.execute(
        "SELECT new_value, typeof(new_value) AS storage FROM audit_log "
        "WHERE table_name='stops' AND row_id=? AND field='approach' "
        "ORDER BY id DESC",
        (stop["id"],),
    ).fetchone()
    assert row is not None
    assert row["new_value"] is None
    assert row["storage"] == "null"

    # POST side: same enum, same rejection code.
    resp = client.post(
        "/api/stops",
        json={
            "route_id": route["id"],
            "seq": 2,
            "kind": "pickup",
            "location_id": farm["id"],
            "approach": "sideways",
        },
        headers=_hdr(admin),
    )
    assert resp.status_code == 400, resp.text
    assert resp.json() == {"error": "invalid_approach"}

    # POST side: an unknown body key is rejected exactly like PATCH.
    resp = client.post(
        "/api/stops",
        json={
            "route_id": route["id"],
            "seq": 2,
            "kind": "pickup",
            "location_id": farm["id"],
            "bogus": 1,
        },
        headers=_hdr(admin),
    )
    assert resp.status_code == 400, resp.text
    assert resp.json() == {"error": "invalid_field"}


def test_post_approach_blank_rejected_null_accepted(client, admin):
    """MINOR 5: POST does not normalise '' to NULL; explicit null stays valid."""
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    body = {
        "route_id": route["id"],
        "seq": 1,
        "kind": "pickup",
        "location_id": farm["id"],
    }

    resp = client.post("/api/stops", json={**body, "approach": ""}, headers=_hdr(admin))
    assert resp.status_code == 400, resp.text
    assert resp.json() == {"error": "invalid_approach"}

    resp = client.post("/api/stops", json={**body, "approach": None}, headers=_hdr(admin))
    assert resp.status_code == 201, resp.text
    assert resp.json()["stop"]["approach"] is None


def test_driver_patch_unknown_key_403(client, admin, driver):
    """MINOR 4: authority before validation — a driver never sees the 400."""
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(client, admin, route["id"], farm["id"], "pickup", 1)
    url = f"/api/stops/{stop['id']}"

    resp = client.patch(url, json={"bogus": 1}, headers=_hdr(driver))
    assert resp.status_code == 403, resp.text
    # Mixed structural + unknown is still a 403, not a 400.
    resp = client.patch(url, json={"seq": 2, "bogus": 1}, headers=_hdr(driver))
    assert resp.status_code == 403, resp.text
    # The admin arm is unchanged: unknown key -> 400 invalid_field.
    resp = client.patch(url, json={"bogus": 1}, headers=_hdr(admin))
    assert resp.status_code == 400, resp.text
    assert resp.json() == {"error": "invalid_field"}
    # Drivers still own directions_text/notes.
    resp = client.patch(url, json={"notes": "gate sticks"}, headers=_hdr(driver))
    assert resp.status_code == 200, resp.text


def test_create_route_location_stop_201(client, admin):
    resp = client.post(
        "/api/routes",
        json={"code": "601-13", "name": "601-13 Nor-Bert"},
        headers=_hdr(admin),
    )
    assert resp.status_code == 201
    route = resp.json()["route"]
    assert route["code"] == "601-13"
    assert route["name"] == "601-13 Nor-Bert"
    assert isinstance(route["id"], int)

    resp = client.post(
        "/api/locations",
        json={
            "kind": "farm",
            "name": "Shuler Dairy Farms",
            "address": "7081 1b Rd, Plymouth, IN",
            "lat": 41.3271,
            "lon": -86.3215,
            "maps_link": "https://maps.app.goo.gl/example",
            "coords_source": "pin",
        },
        headers=_hdr(admin),
    )
    assert resp.status_code == 201
    loc = resp.json()["location"]
    assert loc["kind"] == "farm"
    assert loc["lat"] == 41.3271
    assert loc["coords_source"] == "pin"

    resp = client.post(
        "/api/stops",
        json={
            "route_id": route["id"],
            "seq": 1,
            "kind": "pickup",
            "location_id": loc["id"],
            "approach": "pull-in",
            "directions_text": "Enter from the east drive",
        },
        headers=_hdr(admin),
    )
    assert resp.status_code == 201
    stop = resp.json()["stop"]
    assert stop["route_id"] == route["id"]
    assert stop["location_id"] == loc["id"]
    assert stop["kind"] == "pickup"
    assert stop["seq"] == 1
    assert stop["approach"] == "pull-in"


def test_stop_kind_location_mismatch_400(client, admin):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")

    resp = client.post(
        "/api/stops",
        json={
            "route_id": route["id"],
            "seq": 0,
            "kind": "yard",
            "location_id": farm["id"],
        },
        headers=_hdr(admin),
    )
    assert resp.status_code == 400


def test_route_full_ordering(client, admin):
    route = _mk_route(client, admin)
    yard = _mk_location(client, admin, "yard", "Nor-Bert Yard")
    farm_a = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    farm_b = _mk_location(client, admin, "farm", "Conrad Farms")
    farm_c = _mk_location(client, admin, "farm", "Miller Farms")
    plant = _mk_location(client, admin, "plant", "Greenville Plant")

    # Insertion order deliberately disagrees with the required payload order.
    delivery = _mk_stop(client, admin, route["id"], plant["id"], "delivery", 0)
    seq2 = _mk_stop(client, admin, route["id"], farm_b["id"], "pickup", 2)
    seq1_a = _mk_stop(client, admin, route["id"], farm_a["id"], "pickup", 1)
    yard_stop = _mk_stop(client, admin, route["id"], yard["id"], "yard", 0)
    # MINOR 2 / mutant M6: two pickups share kind AND seq=1, and the one at the
    # HIGHER location id is inserted first, so a tie resolved by the joined
    # location would reverse them. `s.id ASC` is what fixes the order.
    tie_high_loc = _mk_stop(client, admin, route["id"], farm_c["id"], "pickup", 1)
    tie_low_loc = _mk_stop(client, admin, route["id"], farm_a["id"], "pickup", 1)

    body = _full(client, admin)
    assert body["route"]["code"] == "601-13"
    assert [s["id"] for s in body["stops"]] == [
        yard_stop["id"],
        seq1_a["id"],
        tie_high_loc["id"],
        tie_low_loc["id"],
        seq2["id"],
        delivery["id"],
    ]
    assert [(s["kind"], s["seq"]) for s in body["stops"]] == [
        ("yard", 0),
        ("pickup", 1),
        ("pickup", 1),
        ("pickup", 1),
        ("pickup", 2),
        ("delivery", 0),
    ]
    # The tiebreaker is not observable through the payload for equal keys —
    # SQLite's sort is stable and the scan is rowid-ordered, so the two seq=1
    # pickups already arrive in id order either way — hence the contract line.
    assert "s.id ASC" in logic.STOP_ORDER_SQL
    assert {loc["name"] for loc in body["locations"]} == {
        "Nor-Bert Yard",
        "Shuler Dairy Farms",
        "Conrad Farms",
        "Miller Farms",
        "Greenville Plant",
    }


def test_route_full_excludes_deleted(client, admin):
    route = _mk_route(client, admin)
    farm_a = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    farm_b = _mk_location(client, admin, "farm", "Conrad Farms")
    keep = _mk_stop(client, admin, route["id"], farm_a["id"], "pickup", 1)
    drop = _mk_stop(client, admin, route["id"], farm_b["id"], "pickup", 2)

    resp = client.delete(f"/api/stops/{drop['id']}", headers=_hdr(admin))
    assert resp.status_code == 200

    body = _full(client, admin)
    ids = [s["id"] for s in body["stops"]]
    assert keep["id"] in ids
    assert drop["id"] not in ids


def test_route_full_unknown_code_404(client, admin):
    resp = client.get("/api/routes/999-99/full", headers=_hdr(admin))
    assert resp.status_code == 404


def test_route_full_lists_photos(client, admin, conn):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(client, admin, route["id"], farm["id"], "pickup", 1)

    cur = conn.execute(
        "INSERT INTO photos(stop_id, uploaded_by, path, thumb_path, caption, "
        "                    client_uuid, created_at, deleted) "
        "VALUES (?,?,?,?,?,?,?,0)",
        (
            stop["id"],
            admin["id"],
            "photos/abc.jpg",
            "photos/abc_thumb.jpg",
            "Gate on the north side",
            "uuid-active-1",
            "2026-12-09T12:00:00Z",
        ),
    )
    active_id = cur.lastrowid
    conn.execute(
        "INSERT INTO photos(stop_id, uploaded_by, path, thumb_path, caption, "
        "                    client_uuid, created_at, deleted) "
        "VALUES (?,?,?,?,?,?,?,1)",
        (
            stop["id"],
            admin["id"],
            "photos/gone.jpg",
            None,
            None,
            "uuid-deleted-1",
            "2026-12-09T12:00:00Z",
        ),
    )
    conn.commit()

    body = _full(client, admin)
    stop_row = next(s for s in body["stops"] if s["id"] == stop["id"])
    assert stop_row["photos"] == [
        {
            "id": active_id,
            "caption": "Gate on the north side",
            "client_uuid": "uuid-active-1",
            "thumb_path": "photos/abc_thumb.jpg",
            "created_at": "2026-12-09T12:00:00Z",
        }
    ]


# The client contract: these names are locked by the plan, the PWA codes against
# them. Any rename/add/remove here is a silent breaking change (Major 2).
LOCK_LOC = {
    "id",
    "kind",
    "name",
    "address",
    "lat",
    "lon",
    "maps_link",
    "coords_source",
    "created_at",
    "updated_at",
}
LOCK_FULL_STOP = {
    "id",
    "seq",
    "kind",
    "location_id",
    "approach",
    "directions_text",
    "notes",
    "updated_at",
    "photos",
    "location",
}
LOCK_FULL_PHOTO = {"id", "caption", "client_uuid", "thumb_path", "created_at"}
LOCK_SYNC_STOP = {
    "id",
    "route_id",
    "seq",
    "kind",
    "location_id",
    "approach",
    "directions_text",
    "notes",
    "updated_at",
    "deleted",
}
LOCK_SYNC_PHOTO = {
    "id",
    "stop_id",
    "uploaded_by",
    "thumb_path",
    "caption",
    "client_uuid",
    "created_at",
    "deleted",
}


def test_locked_field_sets(client, admin, conn):
    """MAJOR 2: exact key sets of /full and /sync (kills M9); `path` never leaks."""
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(
        client, admin, route["id"], farm["id"], "pickup", 1, approach="pull-in"
    )
    cur = conn.execute(
        "INSERT INTO photos(stop_id, uploaded_by, path, thumb_path, caption, "
        "                    client_uuid, created_at, deleted) "
        "VALUES (?,?,?,?,?,?,?,0)",
        (
            stop["id"],
            admin["id"],
            "photos/abc.jpg",
            "photos/abc_thumb.jpg",
            "Gate on the north side",
            "uuid-lock-1",
            "2026-12-09T12:00:00Z",
        ),
    )
    conn.commit()
    photo_id = cur.lastrowid

    full = _full(client, admin)
    assert set(full) == {"route", "locations", "stops"}
    assert set(full["route"]) == {"id", "code", "name"}
    assert len(full["locations"]) == 1
    assert set(full["locations"][0]) == LOCK_LOC
    stop_row = next(s for s in full["stops"] if s["id"] == stop["id"])
    assert set(stop_row) == LOCK_FULL_STOP
    # The per-stop location carries the same element shape as route_full.locations.
    assert set(stop_row["location"]) == LOCK_LOC
    assert stop_row["location"]["id"] == farm["id"]
    assert [p["id"] for p in stop_row["photos"]] == [photo_id]
    assert set(stop_row["photos"][0]) == LOCK_FULL_PHOTO
    assert "path" not in stop_row["photos"][0]

    sync = client.get("/api/sync", headers=_hdr(admin)).json()
    assert set(sync) == {"me", "routes", "locations", "stops", "photos"}
    assert set(sync["locations"][0]) == LOCK_LOC
    assert set(sync["stops"][0]) == LOCK_SYNC_STOP
    assert set(sync["photos"][0]) == LOCK_SYNC_PHOTO
    # The storage-only `path` column is never part of any photo element.
    assert all("path" not in row for row in sync["photos"])
    assert all("path" not in photo for s in full["stops"] for photo in s["photos"])


def test_sync_includes_tombstones(client, admin, conn):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(client, admin, route["id"], farm["id"], "pickup", 1)

    cur = conn.execute(
        "INSERT INTO photos(stop_id, uploaded_by, path, thumb_path, caption, "
        "                    client_uuid, created_at, deleted) "
        "VALUES (?,?,?,?,?,?,?,0)",
        (
            stop["id"],
            admin["id"],
            "photos/tomb.jpg",
            None,
            "deleted later",
            "uuid-tombstone-1",
            "2026-12-09T12:00:00Z",
        ),
    )
    photo_id = cur.lastrowid
    conn.commit()

    # Timestamps are second-resolution, so backdate the row: "the DELETE bumped
    # updated_at" then holds no matter how fast the test runs (Minor 3).
    stale = "2026-01-01T00:00:00Z"
    conn.execute("UPDATE stops SET updated_at=? WHERE id=?", (stale, stop["id"]))
    conn.commit()
    before = conn.execute(
        "SELECT updated_at FROM stops WHERE id=?", (stop["id"],)
    ).fetchone()["updated_at"]
    assert before == stale

    resp = client.delete(f"/api/stops/{stop['id']}", headers=_hdr(admin))
    assert resp.status_code == 200
    # The photo API is Task 5; simulate a soft-deleted photo directly.
    conn.execute("UPDATE photos SET deleted=1 WHERE id=?", (photo_id,))
    conn.commit()

    resp = client.get("/api/sync", headers=_hdr(admin))
    assert resp.status_code == 200
    body = resp.json()

    stop_row = next(s for s in body["stops"] if s["id"] == stop["id"])
    assert stop_row["deleted"] == 1
    assert stop_row["updated_at"] != before

    photo_row = next(p for p in body["photos"] if p["id"] == photo_id)
    assert photo_row["deleted"] == 1


def test_patch_writes_audit(client, admin, conn):
    route = _mk_route(client, admin)
    farm = _mk_location(client, admin, "farm", "Shuler Dairy Farms")
    stop = _mk_stop(
        client,
        admin,
        route["id"],
        farm["id"],
        "pickup",
        1,
        directions_text="old text",
    )

    resp = client.patch(
        f"/api/stops/{stop['id']}",
        json={"directions_text": "new text", "notes": "gate sticks"},
        headers=_hdr(admin),
    )
    assert resp.status_code == 200, resp.text

    rows = conn.execute(
        "SELECT field, old_value, new_value, actor FROM audit_log "
        "WHERE table_name='stops' AND row_id=? ORDER BY id",
        (stop["id"],),
    ).fetchall()
    by_field = {row["field"]: row for row in rows}
    assert set(by_field) == {"directions_text", "notes"}
    assert by_field["directions_text"]["old_value"] == "old text"
    assert by_field["directions_text"]["new_value"] == "new text"
    assert by_field["notes"]["old_value"] is None
    assert by_field["notes"]["new_value"] == "gate sticks"
    assert by_field["directions_text"]["actor"] == "admin"


def test_sync_includes_me_with_current_role(client, driver, conn):
    conn.execute("UPDATE users SET role='admin' WHERE id=?", (driver["id"],))
    conn.commit()

    resp = client.get("/api/sync", headers=_hdr(driver))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["me"]["username"] == "driver"
    assert body["me"]["role"] == "admin"
    assert isinstance(body["routes"], list)
    assert isinstance(body["locations"], list)
    assert isinstance(body["stops"], list)
    assert isinstance(body["photos"], list)


def test_location_accepts_null_coords(client, admin):
    resp = client.post(
        "/api/locations",
        json={"kind": "yard", "name": "Nor-Bert Yard"},
        headers=_hdr(admin),
    )
    assert resp.status_code == 201
    loc = resp.json()["location"]
    assert loc["lat"] is None
    assert loc["lon"] is None
    assert loc["coords_source"] is None
    assert loc["address"] is None
