"""FastAPI app factory and the auth endpoints (Task 2).

The connection lifecycle is the plan's one rule: `get_conn` opens a fresh
`sqlite3.connect(..., check_same_thread=False)` per request with
`busy_timeout=5000` and `PRAGMA foreign_keys=ON`, and closes it in `finally`.
Plain-`def` endpoints run in FastAPI's threadpool, so a connection created once
in `create_app` would raise "SQLite objects created in a thread can only be
used in that same thread".
"""

import hmac
import os
import sqlite3
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app import auth, db

HERE = Path(__file__).resolve().parent
DEFAULT_DB_PATH = HERE / "data" / "route-guide.db"

SIGNUP_CODE_KEY = "signup_code"


# --- dependencies ---------------------------------------------------------

def get_conn(request: Request):
    """One SQLite connection per request, closed when the response is done."""
    db_path = request.app.state.db_path
    if not Path(db_path).exists():
        # A fresh install (or a deleted file) gets its schema back instead of
        # 500-ing on "no such table"; existing databases pay one stat call.
        db.connect(db_path).close()
    conn = sqlite3.connect(db_path, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    finally:
        conn.close()


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def require_user(request: Request, conn=Depends(get_conn)):
    """Any authenticated user; 401 otherwise."""
    user = auth.current_user(conn, _bearer_token(request))
    if user is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    return user


def require_admin(user=Depends(require_user)):
    """Admins only; 403 for a valid driver token."""
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="admin only")
    return user


# --- helpers --------------------------------------------------------------

def _read_signup_code(conn) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (SIGNUP_CODE_KEY,)).fetchone()
    return None if row is None else row["value"]


def _user_payload(row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
    }


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


# --- app factory ----------------------------------------------------------

def create_app(db_path: str) -> FastAPI:
    app = FastAPI(title="Route Guide API", version="1.0.0")
    app.state.db_path = str(db_path)

    @app.get("/api/health")
    def health():
        # `mirror` is the enum shape from Global Constraints (ok|stale|error|null);
        # Task 7 fills it in, v1 serves null until the NAS mirror exists.
        return {"ok": True, "mirror": None, "mirror_age_s": None}

    @app.post("/api/register", status_code=201)
    def register(
        request: Request,
        body: dict | None = Body(default=None),
        conn=Depends(get_conn),
    ):
        """Self-service driver signup; throttled per client IP.

        A successful register does NOT clear the IP failure bucket (intentional,
        per the plan: only login clears its bucket). A driver who mistypes the
        signup code once stays counted against that IP for the rest of the
        15-minute window — do not "fix" that as a bug.
        """
        data = body if isinstance(body, dict) else {}
        ip = auth.client_ip(request)

        if auth.is_throttled(conn, ip, auth.REGISTER):
            return _error(429, "throttled")

        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        if not username or not password:
            auth.record_failure(conn, ip, auth.REGISTER)
            return _error(400, "missing_fields")

        provided_code = str(data.get("signup_code") or "")
        expected_code = _read_signup_code(conn)
        if not expected_code or not hmac.compare_digest(provided_code, expected_code):
            auth.record_failure(conn, ip, auth.REGISTER)
            return _error(400, "bad_signup_code")

        pw_hash, salt, n, r, p = auth.hash_password(password)
        try:
            cur = conn.execute(
                "INSERT INTO users(username, display_name, role, pw_hash, pw_salt, "
                "                  pw_n, pw_r, pw_p, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    username,
                    str(data.get("display_name") or username),
                    "driver",
                    pw_hash,
                    salt,
                    n,
                    r,
                    p,
                    auth.utcnow_iso(),
                ),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            return _error(409, "duplicate_username")

        auth.prune_expired_sessions(conn)
        row = conn.execute(
            "SELECT id, username, display_name, role FROM users WHERE id=?",
            (cur.lastrowid,),
        ).fetchone()
        return {"user": _user_payload(row)}

    @app.post("/api/login")
    def login(
        body: dict | None = Body(default=None),
        conn=Depends(get_conn),
    ):
        data = body if isinstance(body, dict) else {}
        # Same normalization as the users.username unique index, so derek /
        # Derek / dEREK share one 5-attempt bucket.
        subject = str(data.get("username") or "").strip().lower()
        password = str(data.get("password") or "")
        if not subject or not password:
            return _error(400, "missing_fields")

        if auth.is_throttled(conn, subject, auth.LOGIN):
            return _error(429, "throttled")

        row = conn.execute("SELECT * FROM users WHERE username=?", (subject,)).fetchone()
        if row is None or not row["active"] or not auth.verify_password(password, row):
            auth.record_failure(conn, subject, auth.LOGIN)
            return _error(401, "invalid_credentials")

        auth.clear_failures(conn, subject, auth.LOGIN)
        auth.prune_expired_sessions(conn)
        token = auth.create_session(conn, row["id"])
        return {"token": token, "user": _user_payload(row)}

    @app.post("/api/logout")
    def logout(request: Request, user=Depends(require_user), conn=Depends(get_conn)):
        conn.execute(
            "DELETE FROM sessions WHERE token_sha256=?",
            (auth.token_digest(_bearer_token(request) or ""),),
        )
        conn.commit()
        return {"ok": True}

    @app.get("/api/me")
    def me(user=Depends(require_user)):
        return _user_payload(user)

    return app


app = create_app(os.environ.get("ROUTE_GUIDE_DB", str(HERE / "data" / "route-guide.db")))
