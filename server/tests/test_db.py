"""Schema and connection-helper tests (Task 1)."""

import sqlite3

import pytest

from app import db

NOW = "2026-12-09T00:00:00Z"

APP_TABLES = {
    "audit_log",
    "locations",
    "login_attempts",
    "meta",
    "photos",
    "routes",
    "sessions",
    "stops",
    "users",
}


def _connect(tmp_path):
    return db.connect(str(tmp_path / "rg.db"))


def _route(conn, code="601-13"):
    cur = conn.execute(
        "INSERT INTO routes(code, name, created_at) VALUES (?,?,?)",
        (code, "601-13", NOW),
    )
    return cur.lastrowid


def _location(conn, **over):
    row = {
        "kind": "farm",
        "name": "Nor-Bert",
        "address": "7081 1b Rd, Bremen, IN 46506",
        "lat": None,
        "lon": None,
        "maps_link": None,
        "coords_source": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    row.update(over)
    cur = conn.execute(
        """INSERT INTO locations(kind, name, address, lat, lon, maps_link,
                                 coords_source, created_at, updated_at)
           VALUES (:kind, :name, :address, :lat, :lon, :maps_link,
                   :coords_source, :created_at, :updated_at)""",
        row,
    )
    return cur.lastrowid


def _stop(conn, route_id, location_id, **over):
    row = {
        "route_id": route_id,
        "seq": 0,
        "kind": "pickup",
        "location_id": location_id,
        "approach": None,
        "directions_text": None,
        "notes": None,
        "updated_at": NOW,
    }
    row.update(over)
    cur = conn.execute(
        """INSERT INTO stops(route_id, seq, kind, location_id, approach,
                             directions_text, notes, updated_at)
           VALUES (:route_id, :seq, :kind, :location_id, :approach,
                   :directions_text, :notes, :updated_at)""",
        row,
    )
    return cur.lastrowid


def _user(conn, username="derek"):
    cur = conn.execute(
        """INSERT INTO users(username, display_name, role, created_at)
           VALUES (?,?,?,?)""",
        (username, "Derek", "driver", NOW),
    )
    return cur.lastrowid


def test_connect_creates_schema_idempotent(tmp_path):
    conn = _connect(tmp_path)
    conn.close()
    conn = _connect(tmp_path)  # second connect: schema creation must be a no-op
    names = {
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    row_factory = conn.row_factory
    conn.close()
    assert names == APP_TABLES
    assert len(names) == 9
    assert journal_mode.lower() == "wal"
    assert busy_timeout == 5000
    assert row_factory is sqlite3.Row


def test_lat_lon_nullable(tmp_path):
    conn = _connect(tmp_path)
    loc_id = _location(conn, lat=None, lon=None)
    row = conn.execute("SELECT lat, lon FROM locations WHERE id=?", (loc_id,)).fetchone()
    conn.close()
    assert row["lat"] is None and row["lon"] is None


def test_fk_enforced(tmp_path):
    conn = _connect(tmp_path)
    loc_id = _location(conn)
    with pytest.raises(sqlite3.IntegrityError):
        _stop(conn, route_id=999, location_id=loc_id)
    conn.close()


def test_stop_kind_check(tmp_path):
    conn = _connect(tmp_path)
    route_id = _route(conn)
    loc_id = _location(conn)
    with pytest.raises(sqlite3.IntegrityError):
        _stop(conn, route_id=route_id, location_id=loc_id, kind="sideways")
    conn.close()


def test_approach_check(tmp_path):
    conn = _connect(tmp_path)
    route_id = _route(conn)
    loc_id = _location(conn)
    for i, approach in enumerate(("pull-in", "back-in", "drive-through", None)):
        _stop(conn, route_id=route_id, location_id=loc_id, seq=i, approach=approach)
    with pytest.raises(sqlite3.IntegrityError):
        _stop(conn, route_id=route_id, location_id=loc_id, seq=9, approach="sideways")
    conn.close()


def test_coords_source_check(tmp_path):
    conn = _connect(tmp_path)
    for i, source in enumerate(("pin", "osm_approx", None)):
        _location(conn, name=f"loc-{i}", coords_source=source)
    with pytest.raises(sqlite3.IntegrityError):
        _location(conn, name="bad", coords_source="gps")
    conn.close()


def test_photo_client_uuid_unique(tmp_path):
    conn = _connect(tmp_path)
    route_id = _route(conn)
    loc_id = _location(conn)
    stop_id = _stop(conn, route_id=route_id, location_id=loc_id)
    user_id = _user(conn)
    insert = (
        """INSERT INTO photos(stop_id, uploaded_by, path, client_uuid, created_at)
           VALUES (?,?,?,?,?)"""
    )
    conn.execute(insert, (stop_id, user_id, "photos/1/a.jpg", "uuid-1", NOW))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, (stop_id, user_id, "photos/1/b.jpg", "uuid-1", NOW))
    # Soft-deleted rows fall outside the partial index, so a retry may insert fresh.
    conn.execute("UPDATE photos SET deleted=1 WHERE client_uuid='uuid-1'")
    conn.execute(insert, (stop_id, user_id, "photos/1/c.jpg", "uuid-1", NOW))
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM photos WHERE client_uuid='uuid-1'"
    ).fetchone()["n"]
    conn.close()
    assert count == 2


def test_schema_version_recorded(tmp_path):
    conn = _connect(tmp_path)
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    conn.close()
    assert row is not None
    assert int(row["value"]) == db.SCHEMA_VERSION
