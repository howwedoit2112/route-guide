"""SQLite connection helper and schema for the Route Guide server.

One place owns the schema: `connect()` creates it idempotently and records the
schema version in `meta.schema_version`, which is the contract for the future
SQLite -> Postgres promotion and for any column add.
"""

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL COLLATE NOCASE,
    display_name TEXT,
    role TEXT NOT NULL CHECK(role IN('admin','driver')),
    pw_hash BLOB,
    pw_salt BLOB,
    pw_n INTEGER,
    pw_r INTEGER,
    pw_p INTEGER,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    token_sha256 TEXT UNIQUE NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY,
    subject TEXT NOT NULL,
    kind TEXT NOT NULL,
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    created_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS locations (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN('farm','yard','plant')),
    name TEXT NOT NULL,
    address TEXT,
    lat REAL,
    lon REAL,
    maps_link TEXT,
    coords_source TEXT CHECK(coords_source IN('pin','osm_approx') OR coords_source IS NULL),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stops (
    id INTEGER PRIMARY KEY,
    route_id INTEGER NOT NULL REFERENCES routes(id),
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN('yard','pickup','delivery')),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    approach TEXT CHECK(approach IN('pull-in','back-in','drive-through') OR approach IS NULL),
    directions_text TEXT,
    notes TEXT,
    updated_at TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY,
    stop_id INTEGER NOT NULL REFERENCES stops(id),
    uploaded_by INTEGER NOT NULL REFERENCES users(id),
    path TEXT NOT NULL,
    thumb_path TEXT,
    caption TEXT,
    client_uuid TEXT NOT NULL,
    created_at TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_photos_client_uuid_active
    ON photos(client_uuid) WHERE deleted=0;

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    table_name TEXT NOT NULL,
    row_id INTEGER NOT NULL,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    actor TEXT NOT NULL,
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect(path: str) -> sqlite3.Connection:
    """Open `path` (creating it and the full schema if missing) and configure it.

    WAL + foreign_keys=ON + busy_timeout=5000 + sqlite3.Row. Idempotent: a
    second call on an existing database is a no-op apart from the pragmas.
    """
    db_file = Path(path)
    db_file.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(db_file), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn
