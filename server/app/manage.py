"""Route Guide CLI: database init and signup-code management.

Usage (from `server/`):
    python -m app.manage init-db
    python -m app.manage signup-code show
    python -m app.manage signup-code rotate

The database path comes from `ROUTE_GUIDE_DB`, defaulting to
`server/data/route-guide.db`.
"""

import argparse
import os
import secrets
import sqlite3
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python app/manage.py ...`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402

SERVER_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = SERVER_ROOT / "data" / "route-guide.db"

SIGNUP_CODE_KEY = "signup_code"


def _db_path() -> str:
    return os.environ.get("ROUTE_GUIDE_DB", str(DEFAULT_DB_PATH))


def _read_meta(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return None if row is None else row["value"]


def _write_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


def init_db(path=None) -> str:
    """Create the database and schema if missing. Returns the DB path."""
    path = path or _db_path()
    conn = db.connect(path)
    conn.close()
    print(f"initialized {path} (schema_version={db.SCHEMA_VERSION})")
    return path


def signup_code_show(path=None) -> str:
    """Print the current signup code, generating one if none exists yet."""
    path = path or _db_path()
    conn = db.connect(path)
    try:
        code = _read_meta(conn, SIGNUP_CODE_KEY)
        if code is None:
            code = secrets.token_urlsafe(18)
            _write_meta(conn, SIGNUP_CODE_KEY, code)
            print("no signup code existed; generated one")
    finally:
        conn.close()
    print(code)
    return code


def signup_code_rotate(path=None) -> str:
    """Generate, store, and print a fresh signup code (the only time it is shown)."""
    path = path or _db_path()
    code = secrets.token_urlsafe(18)
    conn = db.connect(path)
    try:
        _write_meta(conn, SIGNUP_CODE_KEY, code)
    finally:
        conn.close()
    print(code)
    return code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="manage.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the SQLite database and schema")

    code_parser = sub.add_parser("signup-code", help="show or rotate the signup code")
    code_sub = code_parser.add_subparsers(dest="action", required=True)
    code_sub.add_parser("show", help="print the current signup code")
    code_sub.add_parser("rotate", help="generate and print a new signup code")

    args = parser.parse_args(argv)

    if args.command == "init-db":
        init_db()
    elif args.command == "signup-code" and args.action == "show":
        signup_code_show()
    elif args.command == "signup-code" and args.action == "rotate":
        signup_code_rotate()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except sqlite3.Error as exc:  # pragma: no cover - CLI surface
        raise SystemExit(f"database error: {exc}")
