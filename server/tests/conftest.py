"""Pytest fixtures for the Route Guide server.

Environment is configured BEFORE `app` is imported (session scoped): the mirror
is off and photo storage points at a throwaway directory.

Fixture contract (later tasks extend, never replace):
  Task 1: `db_path`, `conn`
  Task 2: adds `client`, `admin`, `driver`
  Task 5: adds `stop` (factory)
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["ROUTE_GUIDE_MIRROR"] = "off"
os.environ["ROUTE_GUIDE_PHOTOS"] = tempfile.mkdtemp(prefix="route-guide-photos-")

import pytest  # noqa: E402

from app import db  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _cleanup_photo_dir():
    """Delete the throwaway photo storage directory when the session ends."""
    yield
    shutil.rmtree(os.environ["ROUTE_GUIDE_PHOTOS"], ignore_errors=True)


@pytest.fixture
def db_path(tmp_path):
    """Path to a fresh SQLite database file (schema is created on connect)."""
    return str(tmp_path / "route-guide-test.db")


@pytest.fixture
def conn(db_path):
    """Open connection to the test database; closed on teardown."""
    connection = db.connect(db_path)
    try:
        yield connection
    finally:
        connection.close()


# --- Task 2 fixtures ------------------------------------------------------
# Contract from the plan (Task 1 Step 7): `client` is a TestClient over
# create_app(db_path) with the signup code pre-inserted into meta; `admin` and
# `driver` are user rows plus sessions, each returned as
# {id, username, token, role}. The signup code and fixture password are fixed
# literals because tests must be able to type them.

TEST_SIGNUP_CODE = "task2-signup-code"
FIXTURE_PASSWORD = "fixture-password-123"


@pytest.fixture
def client(db_path):
    """TestClient over create_app(db_path), signup code already in `meta`."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    connection = db.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO meta(key, value) VALUES ('signup_code', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (TEST_SIGNUP_CODE,),
        )
        connection.commit()
    finally:
        connection.close()

    with TestClient(create_app(db_path)) as test_client:
        yield test_client


def _make_user(db_path, username, role):
    from app import auth

    connection = db.connect(db_path)
    try:
        pw_hash, salt, n, r, p = auth.hash_password(FIXTURE_PASSWORD)
        cur = connection.execute(
            "INSERT INTO users(username, display_name, role, pw_hash, pw_salt, "
            "                  pw_n, pw_r, pw_p, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                username,
                username.capitalize(),
                role,
                pw_hash,
                salt,
                n,
                r,
                p,
                auth.utcnow_iso(),
            ),
        )
        user_id = cur.lastrowid
        if user_id is None:  # pragma: no cover - an INSERT always sets it
            raise RuntimeError("INSERT did not return a row id")
        token = auth.create_session(connection, user_id)
        connection.commit()
    finally:
        connection.close()
    return {"id": user_id, "username": username, "token": token, "role": role}


@pytest.fixture
def admin(db_path):
    return _make_user(db_path, "admin", "admin")


@pytest.fixture
def driver(db_path):
    return _make_user(db_path, "driver", "driver")


# --- Task 5 fixtures ------------------------------------------------------
# Contract (plan Task 1 Step 7, line 97): `stop` is a factory creating
# route -> location -> stop through the API as admin and returning
# {route_id, location_id, stop_id}, so `client, admin, stop` compose.


@pytest.fixture
def stop(client, admin):
    """Factory: creates a route + farm location + pickup stop via the API."""

    def _hdr():
        return {"Authorization": f"Bearer {admin['token']}"}

    counter = {"n": 0}

    def _make(kind="pickup", location_kind="farm", name=None):
        counter["n"] += 1
        n = counter["n"]
        code = f"T5-{n}"
        route_resp = client.post(
            "/api/routes",
            json={"code": code, "name": f"Task 5 route {n}"},
            headers=_hdr(),
        )
        assert route_resp.status_code == 201, route_resp.text
        route = route_resp.json()["route"]

        loc_resp = client.post(
            "/api/locations",
            json={"kind": location_kind, "name": name or f"Task 5 farm {n}"},
            headers=_hdr(),
        )
        assert loc_resp.status_code == 201, loc_resp.text
        location = loc_resp.json()["location"]

        stop_resp = client.post(
            "/api/stops",
            json={
                "route_id": route["id"],
                "seq": n,
                "kind": kind,
                "location_id": location["id"],
            },
            headers=_hdr(),
        )
        assert stop_resp.status_code == 201, stop_resp.text
        stop_row = stop_resp.json()["stop"]
        return {
            "route_id": route["id"],
            "location_id": location["id"],
            "stop_id": stop_row["id"],
        }

    return _make
