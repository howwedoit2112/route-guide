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
