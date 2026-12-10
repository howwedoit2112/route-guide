"""Task 6: seed importer tests (the nine names are locked verbatim by the plan).

`importer.run` is HTTP-only, so these tests substitute the loopback client
factory with the app's `TestClient`: every request still traverses the real
FastAPI stack (auth, validation, 201/404 handling) — there is just no socket.
No network is used by the suite.

The seed file is the in-repo canonical `seed/stops.csv` (9 rows x 12 columns).
"""

from contextlib import nullcontext
import csv
import json
from pathlib import Path

import pytest

from app import importer

SEED = Path(__file__).resolve().parents[2] / "seed" / "stops.csv"
CODE = "601-13"


def _seed_rows():
    """The canonical seed rows, as the file itself holds them."""
    with SEED.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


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
    # Every skip carries a reason (a null reason is a silent skip).
    for skip in second["skipped"]:
        assert isinstance(skip["reason"], str) and skip["reason"].strip(), skip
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


# --- Review-round pins (Task 6 fixes M1/M2/m3/m1/m2) ----------------------


def test_dedupe_normalization_locked(api, admin, tmp_path):
    """The locked dedupe rule: casing/spacing variants must not re-create rows.

    Imports the canonical seed, then a variant of the *same* rows with every
    name UPPER-CASED and every address double-spaced (written to tmp; the seed
    file is never touched). casefold + whitespace-collapse must make the second
    import a no-op.
    """
    _import(api, admin)
    assert len(_full(api, admin)["stops"]) == 9

    rows = _seed_rows()
    assert len(rows) == 9
    variant = tmp_path / "stops-variant.csv"
    with variant.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for row in rows:
            row = dict(row)
            row["name"] = row["name"].upper()
            if row["address"]:
                row["address"] = "  ".join(row["address"].split(" "))
            writer.writerow(row)

    second = importer.run("http://testserver", admin["token"], str(variant), False)

    assert second["created_route"] is False
    assert second["created_locations"] == 0
    assert second["created_stops"] == 0
    assert len(second["skipped"]) == 9
    assert all(skip["reason"] for skip in second["skipped"])

    # The normalization itself (probe table from the review).
    assert importer._norm("Nor-Bert ") == importer._norm("  nor-bert")
    assert importer._norm("A\tB") == importer._norm("a  b")
    assert importer._norm("SHULER") == importer._norm("Shuler")
    # Collapse only — it is not a space *remover*.
    assert importer._norm("Al Hay") != importer._norm("AlHay")


def test_coordinate_values_match_seed_csv(api, admin):
    """Non-NULL coordinates equal the CSV's, per row (not merely "not None")."""
    _import(api, admin)
    stored = {loc["name"]: loc for loc in _full(api, admin)["locations"]}

    expected = {
        row["name"]: (float(row["lat"]), float(row["lon"]))
        for row in _seed_rows()
        if row["lat"].strip() and row["lon"].strip()
    }
    assert len(expected) == 6, sorted(expected)

    for name, (lat, lon) in expected.items():
        location = stored[name]
        assert location["lat"] == lat, (name, location["lat"], lat)
        assert location["lon"] == lon, (name, location["lon"], lon)

    # Spot pairs named in the review: one `pin`, one `osm_approx`.
    assert (stored["Powerline Jr."]["lat"], stored["Powerline Jr."]["lon"]) == (
        41.473762,
        -85.909933,
    )
    assert (stored["Nor-Bert"]["lat"], stored["Nor-Bert"]["lon"]) == (
        41.4575143,
        -86.1602165,
    )


def test_maps_link_values_match_seed_csv(api, admin):
    """All nine maps_link values match their CSV row exactly (no crossing)."""
    _import(api, admin)
    stored = {
        loc["name"]: loc["maps_link"] for loc in _full(api, admin)["locations"]
    }
    expected = {row["name"]: row["maps_link"].strip() for row in _seed_rows()}

    assert len(expected) == 9
    assert stored == expected


@pytest.mark.parametrize("bad", ["nan", "inf", "overflow"])
def test_non_finite_coord_rows_skipped(api, admin, conn, tmp_path, bad):
    """NaN/inf cells are skipped with a reason — never stored in a REAL column."""
    rows = _seed_rows()
    for row in rows:
        if row["name"] == "Powerline Jr.":
            row["lat"] = bad
    path = tmp_path / f"nonfinite-{bad}.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    result = importer.run("http://testserver", admin["token"], str(path), False)

    skipped = [skip for skip in result["skipped"] if skip["name"] == "Powerline Jr."]
    assert len(skipped) == 1, result["skipped"]
    assert skipped[0]["reason"] and "lat" in skipped[0]["reason"], skipped[0]
    assert result["created_locations"] == 8
    assert result["created_stops"] == 8
    assert _row_count(conn, "locations") == 8

    full = _full(api, admin)
    assert "Powerline Jr." not in {loc["name"] for loc in full["locations"]}
    # Strict JSON: a stored NaN/inf would make this raise.
    json.dumps(full, allow_nan=False)
