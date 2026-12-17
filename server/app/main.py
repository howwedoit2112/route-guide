"""FastAPI app factory and the API endpoints (Tasks 2-3).

The connection lifecycle is the plan's one rule: `get_conn` opens a fresh
`sqlite3.connect(..., check_same_thread=False)` per request with
`busy_timeout=5000` and `PRAGMA foreign_keys=ON`, and closes it in `finally`.
Plain-`def` endpoints run in FastAPI's threadpool, so a connection created once
in `create_app` would raise "SQLite objects created in a thread can only be
used in that same thread".
"""

import hmac
import logging
import mimetypes
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app import auth, db, geo, logic, mapthumb, nas_mirror, photos

HERE = Path(__file__).resolve().parent
# Task 6 carry-forward: the service must serve the SAME file the CLIs
# (`create-admin`, `print-session`, the seed import) write. `manage.py`
# resolves `server/data/route-guide.db`; this used to resolve the different
# `server/app/data/route-guide.db`, so uvicorn would have served a fresh empty
# database while the populated one sat one directory over — indistinguishable
# from data loss.
DEFAULT_DB_PATH = HERE.parent / "data" / "route-guide.db"
# The fuel-log API (fuel-log/server, the other half of the driver console)
# listens here on the same box; /api/fuel/* on this server proxies to it.
DEFAULT_FUEL_UPSTREAM = "http://127.0.0.1:9120"

logger = logging.getLogger("route_guide.mirror")

SIGNUP_CODE_KEY = "signup_code"

LOCATION_KINDS = ("farm", "yard", "plant")
COORDS_SOURCES = ("pin", "osm_approx")
STOP_KINDS = ("yard", "pickup", "delivery")
STOP_LOCATION_KIND = {"yard": "yard", "pickup": "farm", "delivery": "plant"}
APPROACHES = ("pull-in", "back-in", "drive-through")
# POST /api/stops is PATCH's mirror image: same fields, same 400 invalid_field
# on anything else (Minors 4/5 — symmetry, not two contracts).
STOP_BODY_FIELDS = (
    "route_id",
    "seq",
    "kind",
    "location_id",
    "approach",
    "directions_text",
    "notes",
)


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


def _as_float(value):
    """Optional numeric field: None/'' -> None, else float; ValueError if bogus."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("bool is not a coordinate")
    return float(value)


def _stop_payload(row) -> dict:
    return {
        "id": row["id"],
        "route_id": row["route_id"],
        "seq": row["seq"],
        "kind": row["kind"],
        "location_id": row["location_id"],
        "approach": row["approach"],
        "directions_text": row["directions_text"],
        "notes": row["notes"],
        "updated_at": row["updated_at"],
    }


# --- app factory ----------------------------------------------------------

def _mirror_target(configured: str | None) -> str | None:
    """`ROUTE_GUIDE_MIRROR`: unset/off disables; anything else is the target."""
    if configured is None:
        return None
    value = configured.strip()
    if not value or value.lower() in ("off", "0", "false", "no"):
        return None
    return value


def create_app(db_path: str, mirror_target: str | None = None,
               fuel_upstream: str | None = None,
               fuel_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    target = _mirror_target(
        mirror_target if mirror_target is not None
        else os.environ.get("ROUTE_GUIDE_MIRROR")
    )
    mirror_state = nas_mirror.MirrorState(target=target, enabled=target is not None)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Start the mirror only after the target proves it is writable."""
        if mirror_state.enabled:
            ok, error = nas_mirror.check_sentinel(mirror_state.target or "")
            if ok:
                mirror_state.sentinel_ok = True
                # A restart must not look like "never mirrored" (null) when the
                # share is healthy; carry the last outcome across.
                mirror_state.seed_from_manifest()
                mirror_state.start(app.state.db_path, str(photos.storage_root()))
            else:
                mirror_state.record_sentinel_failure(error or "sentinel failed")
                logger.error(
                    "NAS mirror DISABLED: sentinel write/read failed at %s: %s "
                    "(health reports mirror='error'; fix share auth with a bare "
                    "'net use <share> /persistent:yes', never /user:+ /savecred)",
                    mirror_state.target, error,
                )
        try:
            yield
        finally:
            mirror_state.stop()

    app = FastAPI(title="Route Guide API", version="1.0.0", lifespan=lifespan)
    app.state.db_path = str(db_path)
    app.state.mirror = mirror_state

    @app.exception_handler(photos.PhotoRejected)
    def _photo_rejected(request: Request, exc: photos.PhotoRejected):
        return _error(exc.status, exc.code)

    @app.middleware("http")
    async def photo_content_length_guard(request: Request, call_next):
        """Reject an oversized upload before the multipart body is parsed.

        Locked guard order (Task 5): the Content-Length check must precede any
        body read, so this cannot live in the endpoint (FastAPI parses the
        form before the handler runs). The chunked running cap in
        `photos.read_upload` backstops a missing or lying header.

        Two deliberate consequences:

        - 413 is decided **before auth** (Minor 7). The check never reads the
          body, which is the whole point, so an expired-token client sending an
          oversize upload sees `file_too_large` rather than `401`. Cheap
          pre-parse reject wins; the client retries with a fresh token anyway.
        - With **no Content-Length** (chunked) nothing is rejected here, and
          Starlette spools the file part to temp disk before `read_upload`
          caps it (Minor 6 — streaming guard deferred to the PWA plan; browser
          `fetch()` always sends the header).
        """
        if (request.method == "POST"
                and request.url.path.startswith("/api/stops/")
                and request.url.path.endswith("/photos")
                and photos.content_length_exceeded(request)):
            return _error(413, "file_too_large")
        return await call_next(request)

    @app.get("/api/health")
    def health():
        """Enum-only mirror state: ok|stale|error|null + age.

        The UNC path and any exception text live in the server log and
        `last-mirror.json`; a public payload that echoes a share path tells an
        unauthenticated caller about the LAN.
        """
        state = app.state.mirror
        return {"ok": True, "mirror": state.status(), "mirror_age_s": state.age_s()}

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

    @app.delete("/api/users/{user_id}")
    def disable_user(
        user_id: int,
        user=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        """Admin only: deactivate an account (the v1 'delete').

        The row stays — it still attributes the user's photos/edits — but `active=0`
        refuses login, `require_user` rejects its tokens, and the sessions are dropped
        now instead of waiting for the next prune. Idempotent; disabling yourself is
        refused so the last admin cannot lock the door behind them.
        """
        row = conn.execute(
            "SELECT id, role, active FROM users WHERE id=?", (user_id,)
        ).fetchone()
        if row is None:
            return _error(404, "not_found")
        if row["id"] == user["id"]:
            return _error(400, "cannot_disable_self")
        if row["active"]:
            conn.execute("UPDATE users SET active=0 WHERE id=?", (user_id,))
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            conn.commit()
        return {"ok": True, "user_id": user_id, "active": 0}

    # --- routes / locations / stops (Task 3) ------------------------------

    @app.post("/api/routes", status_code=201)
    def create_route(
        body: dict | None = Body(default=None),
        user=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        data = body if isinstance(body, dict) else {}
        code = str(data.get("code") or "").strip()
        name = str(data.get("name") or "").strip()
        if not code or not name:
            return _error(400, "missing_fields")
        now = auth.utcnow_iso()
        try:
            cur = conn.execute(
                "INSERT INTO routes(code, name, created_by, created_at) VALUES (?,?,?,?)",
                (code, name, user["id"], now),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            return _error(409, "duplicate_code")
        return {
            "route": {
                "id": cur.lastrowid,
                "code": code,
                "name": name,
                "created_at": now,
            }
        }

    @app.get("/api/routes")
    def list_routes(user=Depends(require_user), conn=Depends(get_conn)):
        rows = conn.execute("SELECT id, code, name FROM routes ORDER BY id").fetchall()
        return [{"id": row["id"], "code": row["code"], "name": row["name"]} for row in rows]

    @app.post("/api/locations", status_code=201)
    def create_location(
        body: dict | None = Body(default=None),
        user=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        data = body if isinstance(body, dict) else {}
        kind = str(data.get("kind") or "").strip()
        name = str(data.get("name") or "").strip()
        if not kind or not name:
            return _error(400, "missing_fields")
        if kind not in LOCATION_KINDS:
            return _error(400, "invalid_kind")
        coords_source = data.get("coords_source") or None
        if coords_source is not None and coords_source not in COORDS_SOURCES:
            return _error(400, "invalid_coords_source")
        try:
            lat = _as_float(data.get("lat"))
            lon = _as_float(data.get("lon"))
        except (TypeError, ValueError):
            return _error(400, "invalid_coords")
        address = data.get("address")
        address = None if address is None else str(address)
        maps_link = data.get("maps_link")
        maps_link = None if maps_link is None else str(maps_link)

        now = auth.utcnow_iso()
        cur = conn.execute(
            "INSERT INTO locations(kind, name, address, lat, lon, maps_link, "
            "                        coords_source, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (kind, name, address, lat, lon, maps_link, coords_source, now, now),
        )
        conn.commit()
        row = conn.execute(
            f"SELECT {logic.LOCATION_FIELDS} FROM locations WHERE id=?",
            (cur.lastrowid,),
        ).fetchone()
        return {"location": logic.location_payload(row)}

    @app.post("/api/stops", status_code=201)
    def create_stop(
        body: dict | None = Body(default=None),
        user=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        data = body if isinstance(body, dict) else {}
        if set(data) - set(STOP_BODY_FIELDS):
            return _error(400, "invalid_field")
        kind = str(data.get("kind") or "").strip()
        raw_route_id = data.get("route_id")
        raw_seq = data.get("seq")
        raw_location_id = data.get("location_id")
        if raw_route_id is None or raw_seq is None or not kind or raw_location_id is None:
            return _error(400, "missing_fields")
        try:
            route_id = int(raw_route_id)
            seq = int(raw_seq)
            location_id = int(raw_location_id)
        except (TypeError, ValueError):
            return _error(400, "invalid_value")
        if kind not in STOP_KINDS:
            return _error(400, "invalid_kind")
        if conn.execute("SELECT id FROM routes WHERE id=?", (route_id,)).fetchone() is None:
            return _error(400, "unknown_route")
        location = conn.execute(
            "SELECT id, kind FROM locations WHERE id=?", (location_id,)
        ).fetchone()
        if location is None:
            return _error(400, "unknown_location")
        # The shared-yard/plant design rests on this invariant.
        if STOP_LOCATION_KIND[kind] != location["kind"]:
            return _error(400, "kind_mismatch")
        # Same enum-or-NULL rule as PATCH and the schema CHECK: an empty string
        # is NOT a way to say NULL (explicit `null` is, and is what the Task 6
        # importer sends) — Minor 5, POST/PATCH symmetry.
        approach = data.get("approach")
        if approach is not None and approach not in APPROACHES:
            return _error(400, "invalid_approach")

        now = auth.utcnow_iso()
        cur = conn.execute(
            "INSERT INTO stops(route_id, seq, kind, location_id, approach, "
            "                   directions_text, notes, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                route_id,
                seq,
                kind,
                location_id,
                approach,
                data.get("directions_text"),
                data.get("notes"),
                now,
            ),
        )
        conn.commit()
        row = conn.execute(
            f"SELECT {logic.STOP_FIELDS} FROM stops WHERE id=?", (cur.lastrowid,)
        ).fetchone()
        return {"stop": _stop_payload(row)}

    @app.patch("/api/stops/{stop_id}")
    def update_stop(
        stop_id: int,
        body: dict | None = Body(default=None),
        user=Depends(require_user),
        conn=Depends(get_conn),
    ):
        data = body if isinstance(body, dict) else {}
        row = conn.execute(
            f"SELECT {logic.STOP_FIELDS} FROM stops WHERE id=?", (stop_id,)
        ).fetchone()
        if row is None or row["deleted"]:
            return _error(404, "not_found")

        # Field-level authority runs FIRST, and it is universal: drivers own
        # directions_text/notes; every other key — the structural fields
        # (seq/kind/location_id/approach, where a wrong value sends a relief
        # driver to the wrong side of a farm) *and* an unknown one — is
        # admin-only. Checking the role before the unknown-key check is what
        # makes "authority before validation" hold everywhere: a driver gets
        # 403, never a 400 hint. (Minor 4.)
        if user["role"] != "admin" and set(data) - {"directions_text", "notes"}:
            return _error(403, "admin only")

        allowed = (
            "seq",
            "kind",
            "location_id",
            "approach",
            "directions_text",
            "notes",
        )
        unknown = set(data) - set(allowed)
        if unknown:
            return _error(400, "invalid_field")

        changes = {}
        if "seq" in data:
            try:
                seq = int(data["seq"])
            except (TypeError, ValueError):
                return _error(400, "invalid_value")
            if seq != row["seq"]:
                changes["seq"] = seq
        if "kind" in data:
            kind = str(data["kind"]).strip()
            if kind not in STOP_KINDS:
                return _error(400, "invalid_kind")
            if kind != row["kind"]:
                changes["kind"] = kind
        if "location_id" in data:
            try:
                location_id = int(data["location_id"])
            except (TypeError, ValueError):
                return _error(400, "invalid_value")
            if location_id != row["location_id"]:
                changes["location_id"] = location_id
        if "approach" in data:
            # Mirrors the schema CHECK: enum or NULL, nothing else.
            approach = data["approach"]
            if approach is not None and approach not in APPROACHES:
                return _error(400, "invalid_approach")
            if approach != row["approach"]:
                changes["approach"] = approach
        for field in ("directions_text", "notes"):
            if field in data:
                value = data[field]
                if value is not None and not isinstance(value, str):
                    return _error(400, "invalid_value")
                if value != row[field]:
                    changes[field] = value

        if "kind" in changes or "location_id" in changes:
            new_kind = changes.get("kind", row["kind"])
            new_location_id = changes.get("location_id", row["location_id"])
            location = conn.execute(
                "SELECT id, kind FROM locations WHERE id=?", (new_location_id,)
            ).fetchone()
            if location is None:
                return _error(400, "unknown_location")
            if STOP_LOCATION_KIND[new_kind] != location["kind"]:
                return _error(400, "kind_mismatch")

        if changes:
            # Field names come from the fixed allowlist above, never the body.
            assignments = ", ".join(f"{field}=?" for field in changes)
            conn.execute(
                f"UPDATE stops SET {assignments}, updated_at=? WHERE id=?",
                (*changes.values(), auth.utcnow_iso(), stop_id),
            )
            for field, new_value in changes.items():
                logic.audit(
                    conn,
                    "stops",
                    stop_id,
                    field,
                    row[field],
                    new_value,
                    user["username"],
                )
            conn.commit()

        updated = conn.execute(
            f"SELECT {logic.STOP_FIELDS} FROM stops WHERE id=?", (stop_id,)
        ).fetchone()
        return {"stop": _stop_payload(updated)}

    @app.delete("/api/stops/{stop_id}")
    def delete_stop(
        stop_id: int,
        user=Depends(require_admin),
        conn=Depends(get_conn),
    ):
        row = conn.execute(
            "SELECT id, deleted FROM stops WHERE id=?", (stop_id,)
        ).fetchone()
        if row is None:
            return _error(404, "not_found")
        if not row["deleted"]:
            conn.execute(
                "UPDATE stops SET deleted=1, updated_at=? WHERE id=?",
                (auth.utcnow_iso(), stop_id),
            )
            conn.commit()
        return {"ok": True}

    # --- map thumbnails (Task 9) ------------------------------------------

    @app.get("/api/locations/{location_id}/map-thumb")
    def location_map_thumb(
        location_id: int,
        user=Depends(require_user),
        conn=Depends(get_conn),
    ):
        """Server-rendered 512x512 JPEG for one location (any authenticated user).

        A cache, not data: `mapthumb.render_or_load` re-renders only when the
        file is missing or `coords_source`/coords changed, so the response is
        cacheable for a week. A failed tile fetch is a 502 and caches nothing.
        """
        try:
            data = mapthumb.render_or_load(conn, location_id)
        except mapthumb.LocationNotFound:
            return _error(404, "not_found")
        except mapthumb.TileFetchFailed:
            return _error(502, "tile_fetch_failed")
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=604800"},
        )

    # --- photos (Task 5) --------------------------------------------------

    @app.post("/api/stops/{stop_id}/photos", status_code=201)
    def upload_photo(
        stop_id: int,
        user=Depends(require_user),
        conn=Depends(get_conn),
        file: UploadFile = File(...),
        caption: str | None = Form(default=None),
        client_uuid: str = Form(...),
    ):
        """Any authenticated user uploads; files and names are server-made."""
        row = conn.execute(
            "SELECT id FROM stops WHERE id=? AND deleted=0", (stop_id,)
        ).fetchone()
        if row is None:
            return _error(404, "not_found")
        data = photos.read_upload(file)
        photo = photos.save_photo(
            conn, stop_id, user["id"], data, caption, client_uuid
        )
        return {"photo": photo}

    def _photo_file(conn, photo_id: int, column: str):
        row = conn.execute(
            f"SELECT id, {column} AS rel FROM photos WHERE id=? AND deleted=0",
            (photo_id,),
        ).fetchone()
        if row is None or not row["rel"]:
            raise photos.PhotoRejected(404, "not_found")
        path = photos.resolve_photo_path(row["rel"])
        try:
            return path.read_bytes()
        except OSError:
            raise photos.PhotoRejected(404, "not_found") from None

    def _image_response(request: Request, data: bytes):
        etag = photos.etag_for(data)
        headers = {
            "ETag": etag,
            "Cache-Control": "private, max-age=31536000, immutable",
        }
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(content=data, media_type="image/jpeg", headers=headers)

    @app.get("/api/photos/{photo_id}")
    def get_photo(
        photo_id: int,
        request: Request,
        user=Depends(require_user),
        conn=Depends(get_conn),
    ):
        """Bearer required — never token-in-query (it would land in logs)."""
        return _image_response(request, _photo_file(conn, photo_id, "path"))

    @app.get("/api/photos/{photo_id}/thumb")
    def get_photo_thumb(
        photo_id: int,
        request: Request,
        user=Depends(require_user),
        conn=Depends(get_conn),
    ):
        return _image_response(request, _photo_file(conn, photo_id, "thumb_path"))

    @app.delete("/api/photos/{photo_id}")
    def delete_photo(
        photo_id: int,
        user=Depends(require_user),
        conn=Depends(get_conn),
    ):
        """Uploader or admin; soft delete keeps the row as a tombstone."""
        row = conn.execute(
            "SELECT id, uploaded_by, deleted FROM photos WHERE id=?", (photo_id,)
        ).fetchone()
        if row is None or row["deleted"]:
            return _error(404, "not_found")
        if user["role"] != "admin" and row["uploaded_by"] != user["id"]:
            return _error(403, "not_uploader")
        conn.execute("UPDATE photos SET deleted=1 WHERE id=?", (photo_id,))
        conn.commit()
        return {"ok": True}

    @app.get("/api/routes/{code}/full")
    def route_full(code: str, user=Depends(require_user), conn=Depends(get_conn)):
        payload = logic.route_full(conn, code)
        if payload is None:
            return _error(404, "not_found")
        return payload

    @app.get("/api/sync")
    def sync(user=Depends(require_user), conn=Depends(get_conn)):
        return logic.sync_payload(conn, user)

    # --- Google Maps link resolver (Task 4) -------------------------------

    @app.post("/api/resolve-link")
    def resolve_link(body: Any = Body(default=None), user=Depends(require_admin)):
        """Resolve a pasted Maps link; always 200, failures carry kind='error'.

        `body` is `Any`, not `dict`: a JSON list/string is a request-shape
        oddity, and the plan's contract is "always 200; failures carry
        kind:error" — typing it `dict` made FastAPI answer 422 instead. Full
        422/500 error-envelope unification is deferred to the PWA plan
        (controller ruling, Task 4 review).

        Admin-only (Global Constraints field-level authority), and the fetch
        itself is SSRF-guarded inside `geo.resolve_maps_link` — this handler
        must never widen that guard by passing a custom fetch.
        """
        data = body if isinstance(body, dict) else {}
        url = data.get("url")
        if not isinstance(url, str) or not url.strip():
            return geo.error_result("missing_url")
        return geo.resolve_maps_link(url.strip())

    # --- NAS mirror (Task 7) ---------------------------------------------

    @app.post("/api/backup")
    def backup(user=Depends(require_admin)):
        """Admin-only: run the mirror now and return `mirror_now`'s dict.

        `mirror_now` never raises, so a dead share answers 200 with
        `{"ok": false, "error": ...}` — the caller reads the result instead of
        parsing a 500. Errors carry share paths/exception text here and in the
        log; `/api/health` stays enum-only.
        """
        state = app.state.mirror
        if not state.enabled:
            return {"ok": False, "error": "mirror_disabled"}

        result = nas_mirror.mirror_now(
            app.state.db_path, str(photos.storage_root()), state.target or ""
        )
        if result.get("ok"):
            state.record_success(result)
        else:
            state.record_failure(result.get("error") or "mirror failed")
        return result

    # --- Fuel Log proxy (2026-12-16) --------------------------------------
    # The PWA's CSP is `default-src 'self'`, so the Fuel tab cannot call
    # fuel.trihardgaming.com cross-origin. It calls /api/fuel/* here and this
    # server forwards to the fuel-log API on the same box (127.0.0.1:9120).
    # Only the client's own Authorization header is forwarded — the proxy holds
    # no fuel credentials, and the two apps keep their own sessions/DBs.
    fuel_base = (
        fuel_upstream
        or os.environ.get("ROUTE_GUIDE_FUEL_API")
        or DEFAULT_FUEL_UPSTREAM
    ).rstrip("/")

    @app.api_route("/api/fuel/{path:path}", methods=["GET", "POST", "PATCH", "DELETE"])
    async def fuel_proxy(path: str, request: Request):
        if ".." in path.split("/"):
            return JSONResponse(status_code=404,
                                content={"error": {"code": "not_found",
                                                   "message": "No such fuel endpoint."}})
        headers = {}
        auth_header = request.headers.get("authorization")
        if auth_header:
            headers["authorization"] = auth_header
        body = await request.body()
        if body:
            headers["content-type"] = request.headers.get("content-type", "application/json")
        client_kwargs: dict[str, Any] = {"timeout": 30.0}
        if fuel_transport is not None:
            client_kwargs["transport"] = fuel_transport
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                upstream = await client.request(
                    request.method,
                    f"{fuel_base}/api/{path.lstrip('/')}",
                    headers=headers,
                    content=body or None,
                    params=list(request.query_params.multi_items()),
                )
        except httpx.HTTPError:
            return JSONResponse(status_code=502, content={
                "error": {"code": "fuel_api_unreachable",
                          "message": "Fuel service is not reachable right now."},
            })
        passthrough_headers = {}
        disposition = upstream.headers.get("content-disposition")
        if disposition:
            passthrough_headers["content-disposition"] = disposition
        media_type = (upstream.headers.get("content-type") or "application/json").split(";")[0].strip()
        return Response(content=upstream.content, status_code=upstream.status_code,
                        media_type=media_type, headers=passthrough_headers)

    # --- PWA public root (Task 1) ----------------------------------------
    # Pin I5: the served root is `pwa/public` — shipping files only. Mounting
    # `pwa/` would publish tests/, tools/, keystore/ and APKs on the live
    # hostname (C1); `test_repo_tree_not_served` is the tripwire.
    #
    # Absolute path, never cwd-relative: the launcher runs with cwd=server/,
    # so a relative "pwa" would resolve to server/pwa and raise.
    mimetypes.add_type("application/manifest+json", ".webmanifest")  # M1: native on 3.14.9; insurance only
    pwa_root = Path(
        os.environ.get("ROUTE_GUIDE_PWA") or Path(__file__).parents[2] / "pwa" / "public"
    )
    pwa_mounted = pwa_root.is_dir()
    if pwa_mounted:
        # Added AFTER every route: insertion-order precedence means /api/*,
        # /docs and /openapi.json keep winning over the "/" catch-all.
        app.mount("/", StaticFiles(directory=str(pwa_root), html=True), name="pwa")
    else:
        # Exists-guard (I5.1): check_dir=True would raise RuntimeError at
        # IMPORT and kill the whole pytest suite (it imports app.main at
        # module scope). Warn + skip; the API keeps serving.
        logger.warning(
            "PWA mount skipped: served root %s does not exist "
            "(set ROUTE_GUIDE_PWA to override; API routes unaffected)", pwa_root,
        )

    # CSP exempt set, matched on PATH SEGMENTS — not string prefixes. A bare
    # `startswith("/api")` would also exempt a future static `/apidocs.html`;
    # first-segment membership keeps `/apifoo` guarded (pinned by
    # `test_csp_header_on_static_only`). `/docs/oauth2-redirect` stays covered
    # by the prefix+"/" rule.
    _csp_exempt_prefixes = ("/api", "/docs", "/redoc")
    _csp_exempt_exact = ("/openapi.json",)

    def _csp_exempt_path(path: str) -> bool:
        return path in _csp_exempt_exact or any(
            path == prefix or path.startswith(prefix + "/")
            for prefix in _csp_exempt_prefixes
        )

    @app.middleware("http")
    async def pwa_csp_guard(request: Request, call_next):
        """CSP + no-cache on mount-served responses (security #6 XSS exfil control).

        Swagger UI at /docs, ReDoc at /redoc, /openapi.json and the JSON API
        stay exempt so they keep working (they load bundles from a CDN) — and
        so they keep their own caching semantics.
        A missing static asset raises HTTPException inside the mount; FastAPI
        renders that 404 and this middleware still attaches the headers to it —
        harmless, since nothing is rendered from an empty 404 body.

        `Cache-Control: no-cache` on the same surface: the shell is served from
        disk, so a browser (or an edge) holding a stale `/ui.js` for hours can
        keep a broken or outdated app alive after a deploy. `no-cache` means
        "revalidate before use" — the ETag makes that a cheap 304 at the local
        origin — never "don't store".
        """
        response = await call_next(request)
        if pwa_mounted and not _csp_exempt_path(request.url.path):
            response.headers.setdefault("Content-Security-Policy", "default-src 'self'")
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    return app


app = create_app(os.environ.get("ROUTE_GUIDE_DB", str(DEFAULT_DB_PATH)))
