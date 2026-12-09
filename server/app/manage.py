"""Route Guide CLI: database init, signup-code management, accounts, sessions.

Usage (from `server/`):
    python -m app.manage init-db
    python -m app.manage signup-code show
    python -m app.manage signup-code rotate
    python -m app.manage create-admin derek "Derek Thomas"
    python -m app.manage print-session derek

The database path comes from `ROUTE_GUIDE_DB`, defaulting to
`server/data/route-guide.db`.
"""

import argparse
import getpass
import os
import secrets
import sqlite3
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python app/manage.py ...`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import auth, db  # noqa: E402

SERVER_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = SERVER_ROOT / "data" / "route-guide.db"
FIRST_LOGINS_PATH = SERVER_ROOT / "FIRST-LOGINS.txt"  # gitignored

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
    """Generate, store, and print a fresh signup code."""
    path = path or _db_path()
    code = secrets.token_urlsafe(18)
    conn = db.connect(path)
    try:
        _write_meta(conn, SIGNUP_CODE_KEY, code)
    finally:
        conn.close()
    print(code)
    return code


def create_admin(username: str, display_name=None, password=None, path=None) -> bool:
    """Create an admin account; prompts once for the password unless one is given.

    The temporary password is appended to `server/FIRST-LOGINS.txt` (gitignored,
    the FuelLog pattern) so it can be handed out; Derek changes it afterwards.
    Returns True when the account was created.

    The prompt uses `getpass`, which reads the console directly: piping stdin
    (`echo pw | python -m app.manage create-admin ...`) hangs. For scripted or
    non-interactive use, call `create_admin(..., password="...")` directly
    instead of driving the CLI.
    """
    username = username.strip()
    if not username:
        print("username must not be empty", file=sys.stderr)
        return False
    path = path or _db_path()

    if password is None:
        password = getpass.getpass(f"Password for {username}: ")
        if not password:
            print("password must not be empty", file=sys.stderr)
            return False

    conn = db.connect(path)
    try:
        if conn.execute(
            "SELECT 1 FROM users WHERE username=?", (username,)
        ).fetchone():
            print(f"user '{username}' already exists", file=sys.stderr)
            return False
        pw_hash, salt, n, r, p = auth.hash_password(password)
        conn.execute(
            "INSERT INTO users(username, display_name, role, pw_hash, pw_salt, "
            "                  pw_n, pw_r, pw_p, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                username,
                display_name or username,
                "admin",
                pw_hash,
                salt,
                n,
                r,
                p,
                auth.utcnow_iso(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    _append_first_login(username, display_name or username, password)
    print(f"created admin {username}")
    print(f"temporary password recorded in {FIRST_LOGINS_PATH}")
    return True


def _append_first_login(username: str, display_name: str, password: str) -> None:
    new_file = not FIRST_LOGINS_PATH.exists()
    with open(FIRST_LOGINS_PATH, "a", encoding="utf-8") as handle:
        if new_file:
            handle.write(
                "# route-guide temporary logins — delete this file after handing "
                "them out (gitignored)\n"
                "# created_at                 username      role   display_name  password\n"
            )
        handle.write(
            f"{auth.utcnow_iso()}  {username:<13} {'admin':<6} "
            f"{display_name}  {password}\n"
        )


def print_session(username: str, path=None) -> str | None:
    """Mint a bearer token for `username` (the admin-recovery path)."""
    conn = db.connect(path or _db_path())
    try:
        row = conn.execute(
            "SELECT id, username FROM users WHERE username=?", (username.strip(),)
        ).fetchone()
        if row is None:
            print(f"no such user: {username}", file=sys.stderr)
            return None
        if not conn.execute(
            "SELECT active FROM users WHERE id=?", (row["id"],)
        ).fetchone()["active"]:
            print(f"user '{username}' is inactive", file=sys.stderr)
            return None
        token = auth.create_session(conn, row["id"])
    finally:
        conn.close()
    print(token)
    return token


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="manage.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the SQLite database and schema")

    code_parser = sub.add_parser("signup-code", help="show or rotate the signup code")
    code_sub = code_parser.add_subparsers(dest="action", required=True)
    code_sub.add_parser("show", help="print the current signup code")
    code_sub.add_parser("rotate", help="generate and print a new signup code")

    admin_parser = sub.add_parser(
        "create-admin",
        help="create an admin account (prompts on the console; for scripts call "
        "create_admin(..., password=...) directly — piped stdin hangs getpass)",
    )
    admin_parser.add_argument("username")
    admin_parser.add_argument(
        "display_name", nargs="?", default=None, help="defaults to the username"
    )

    session_parser = sub.add_parser("print-session", help="mint a bearer token for a user")
    session_parser.add_argument("username")

    args = parser.parse_args(argv)

    if args.command == "init-db":
        init_db()
    elif args.command == "signup-code" and args.action == "show":
        signup_code_show()
    elif args.command == "signup-code" and args.action == "rotate":
        signup_code_rotate()
    elif args.command == "create-admin":
        return 0 if create_admin(args.username, args.display_name) else 1
    elif args.command == "print-session":
        return 0 if print_session(args.username) else 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except sqlite3.Error as exc:  # pragma: no cover - CLI surface
        raise SystemExit(f"database error: {exc}")
