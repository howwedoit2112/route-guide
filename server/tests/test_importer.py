"""Task 6: seed importer tests (the nine names are locked verbatim by the plan).

`importer.run` is HTTP-only, so these tests substitute the loopback client
factory with the app's `TestClient`: every request still traverses the real
FastAPI stack (auth, validation, 201/404 handling) — there is just no socket.
No network is used by the suite.

The seed file is the in-repo canonical `seed/stops.csv` (9 rows x 12 columns).
"""

from contextlib import nullcontext
from pathlib import Path

import pytest

from app import importer

SEED = Path(__file__).resolve().parents[2] / "seed" / "stops.csv"
CODE = "601-13"


def _hdr(admin):
    return {"Authorization": f"Bearer {admin['token']}"}


@pytest.fixture
def api(client, monkeypatch):
    """The TestClient, wired in as the importer's transport (no sockets)."""
    monkeypatch.setattr(importer, "client_for", lambda base_url: nullcontext(client))
    return client


def _import(api, admin, dry_run=False):
    return importer.run("http://testserver", admin["token"], str(SEED), dry_run)


def _full(api, admin):
    resp = api.get(f"/api/routes/{CODE}/full", headers=_hdr(admin))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _stops_by_name(full):
    return {stop["location"]["name"]: stop for stop in full["stops"]}


def _stop_for(stops, needle):
    matches = [stop for name, stop in stops.items() if needle in name]
    assert len(matches) == 1, f"{needle!r} matched {[s['location']['name'] for s in matches]}"
    return matches[0]


def _row_count(conn, table):
    return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def _all_counts(conn):
    return {table: _row_count(conn, table) for table in ("routes", "locations", "stops")}


def test_dry_run_writes_nothing(api, admin, conn):
    result = _import(api, admin, dry_run=True)

    assert result["created_route"] is False
    assert result["created_locations"] == 0
    assert result["created_stops"] == 0
    assert _all_counts(conn) == {"routes": 0, "locations": 0, "stops": 0}
    resp = api.get(f"/api/routes/{CODE}/full", headers=_hdr(admin))
    assert resp.status_code == 404


def test_commit_creates_route_locations_stops(api, admin):
    result = _import(api, admin)

    assert result["created_route"] is True
    assert result["created_locations"] == 9
    assert result["created_stops"] == 9

    full = _full(api, admin)
    assert full["route"]["code"] == CODE
    assert len(full["locations"]) == 9
    assert len(full["stops"]) == 9
    assert full["stops"][0]["kind"] == "yard"
    assert full["stops"][0]["location"]["name"].startswith("Kirkdorffer")
    # Composed-notes pin: county prefix is part of the stored format.
    for stop in full["stops"]:
        assert stop["notes"].startswith("[county: "), stop["notes"]


def test_commit_is_idempotent(api, admin, conn):
    first = _import(api, admin)
    assert first["created_route"] is True
    assert first["created_locations"] == 9
    assert first["created_stops"] == 9
    before = _all_counts(conn)

    second = _import(api, admin)

    assert second["created_route"] is False
    assert second["created_locations"] == 0
    assert second["created_stops"] == 0
    assert len(second["skipped"]) == 9
    assert _all_counts(conn) == before == {"routes": 1, "locations": 9, "stops": 9}
    full = _full(api, admin)
    assert len(full["locations"]) == 9
    assert len(full["stops"]) == 9


def test_null_coords_rows_import(api, admin):
    _import(api, admin)
    stops = _stops_by_name(_full(api, admin))

    for needle, address_part in (
        ("Kirkdorffer", "69256 Co Rd 15"),
        ("Conrad", "7551 E 200 S"),
        ("Shuler", "Shuler Dairy Farms"),
    ):
        location = _stop_for(stops, needle)["location"]
        assert location["lat"] is None, f"{needle}: lat {location['lat']}"
        assert location["lon"] is None, f"{needle}: lon {location['lon']}"
        assert location["address"] and address_part in location["address"]


def test_seed_rows_keep_maps_link(api, admin):
    _import(api, admin)
    full = _full(api, admin)

    assert len(full["locations"]) == 9
    for location in full["locations"]:
        assert location["maps_link"], location["name"]
        assert location["maps_link"].startswith("https://"), location["maps_link"]

    stops = _stops_by_name(full)
    for needle in ("Kirkdorffer", "Conrad", "Shuler"):
        location = _stop_for(stops, needle)["location"]
        assert location["lat"] is None
        assert location["address"]
        assert location["maps_link"]


def test_empty_address_stored_null(api, admin):
    _import(api, admin)
    stops = _stops_by_name(_full(api, admin))

    for needle in ("Powerline", "Grabowski", "Al Hay", "Foltz"):
        location = _stop_for(stops, needle)["location"]
        assert location["address"] is None, (needle, location["address"])


def test_delivery_ordered_last_despite_seq_0(api, admin):
    _import(api, admin)
    stops = _full(api, admin)["stops"]

    kinds = [stop["kind"] for stop in stops]
    assert kinds[0] == "yard"
    assert kinds[-1] == "delivery"
    assert kinds.count("pickup") == 7
    # Both rows carry the CSV's seq=0; kind ordering is what sorts them apart.
    assert stops[0]["seq"] == 0
    assert stops[-1]["seq"] == 0
    assert stops[-1]["location"]["name"].startswith("Foremost Farms")


def test_coords_source_mapped(api, admin):
    _import(api, admin)
    stops = _stops_by_name(_full(api, admin))

    expected = {
        "Kirkdorffer": None,
        "Powerline": "pin",
        "Grabowski": "pin",
        "Nor-Bert": "osm_approx",
        "Conrad": None,
        "Al Hay": "pin",
        "Foltz": "pin",
        "Shuler": None,
        "Foremost": "osm_approx",
    }
    assert len(expected) == 9
    for needle, source in expected.items():
        location = _stop_for(stops, needle)["location"]
        assert location["coords_source"] == source, (needle, location["coords_source"])


def test_approach_column_mapped(api, admin):
    _import(api, admin)
    stops = _full(api, admin)["stops"]

    approaches = [stop["approach"] for stop in stops]
    assert approaches.count("pull-in") == 4
    assert approaches.count("back-in") == 3
    assert approaches.count(None) == 2

    by_kind = {stop["kind"]: stop for stop in stops}
    assert by_kind["yard"]["approach"] is None
    assert by_kind["delivery"]["approach"] is None
