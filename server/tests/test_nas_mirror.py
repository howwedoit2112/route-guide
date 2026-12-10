"""Task 7 tests: NAS mirror, sentinel prerequisite, health enum, DB defaults.

Locked test names from the plan (lines 365-369). Everything here runs against
`tmp_path` — the real NAS target and the production database are never touched
by the suite (conftest sets `ROUTE_GUIDE_MIRROR=off`; the enum test passes an
explicit tmp target).

The three invariants the tests exist to protect:

- `mirror_now` never raises. A dead share must record `ok=False` and keep the
  server serving; a raising mirror would take down the request handler.
- Snapshots rotate to the newest 30. Unbounded growth silently fills the share.
- `/api/health` exposes an **enum only**. The UNC path and the exception text
  live in the server log and `last-mirror.json` — never in a public payload.
- Photos are copied new/changed only (size + 2 s mtime skip). Re-sending the
  whole tree on every debounce run is pure SMB cost.
"""

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app import auth, db, main as main_module, manage, nas_mirror

SNAPSHOT_RE = re.compile(r"^route-guide-\d{8}T\d{6}(\d{6})?Z(-\d{3})?\.db$")
HEALTH_MIRROR_VALUES = {"ok", "stale", "error", None}


def _seed_route(db_path: Path, code: str = "601-13") -> None:
    """One route row, so a snapshot can be proven to carry real content."""
    conn = db.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO routes(code, name, created_at) VALUES (?,?,?)",
            (code, "Mirror test route", auth.utcnow_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def _snapshots(target: Path) -> list[Path]:
    backup = target / "backup"
    if not backup.is_dir():
        return []
    return sorted(p for p in backup.iterdir() if p.suffix == ".db")


# --- locked test 1 --------------------------------------------------------


def test_mirror_writes_snapshot_and_manifest(tmp_path):
    db_path = tmp_path / "route-guide.db"
    _seed_route(db_path)

    photos_dir = tmp_path / "photos"
    (photos_dir / "7").mkdir(parents=True)
    (photos_dir / "7" / "abc.jpg").write_bytes(b"jpeg-bytes-here")

    target = tmp_path / "nas"

    result = nas_mirror.mirror_now(str(db_path), str(photos_dir), str(target))

    assert result["ok"] is True, result
    assert result["error"] is None

    snapshots = _snapshots(target)
    assert len(snapshots) == 1, snapshots
    assert SNAPSHOT_RE.match(snapshots[0].name), snapshots[0].name

    # The snapshot is a readable database with the live row, not a copy of WAL.
    snap = sqlite3.connect(str(snapshots[0]))
    try:
        rows = snap.execute("SELECT code FROM routes").fetchall()
    finally:
        snap.close()
    assert rows == [("601-13",)]

    # New/changed photo files are mirrored byte-for-byte.
    mirrored = target / "photos" / "7" / "abc.jpg"
    assert mirrored.read_bytes() == b"jpeg-bytes-here"

    manifest = json.loads((target / "last-mirror.json").read_text(encoding="utf-8"))
    assert manifest["ok"] is True
    assert manifest["error"] is None
    assert manifest["snapshot"] == snapshots[0].name
    # The cache exclusion is documented where a restore will read it.
    blob = json.dumps(manifest).lower()
    assert "mapthumbs" in blob
    assert "not mirrored" in blob or "deliberately" in blob

    # A missing photos dir is tolerated (none exists yet in production).
    empty_photos = tmp_path / "no-photos"
    second = nas_mirror.mirror_now(str(db_path), str(empty_photos), str(target / "nas2"))
    assert second["ok"] is True, second

    # A missing mapthumbs dir is tolerated too.
    assert not (photos_dir / "mapthumbs").exists()
    assert second["ok"] is True


# --- locked test 2 --------------------------------------------------------


def test_mirror_failure_recorded_not_raised(tmp_path):
    db_path = tmp_path / "route-guide.db"
    _seed_route(db_path)
    photos_dir = tmp_path / "photos"

    # A plain file where the target directory should be: mkdir must fail.
    bogus = tmp_path / "not-a-directory"
    bogus.write_text("i am a file", encoding="utf-8")

    result = nas_mirror.mirror_now(str(db_path), str(photos_dir), str(bogus))

    assert result["ok"] is False
    assert isinstance(result["error"], str) and result["error"]

    # Still never raises on the second attempt, and it returns a fresh dict.
    again = nas_mirror.mirror_now(str(db_path), str(photos_dir), str(bogus))
    assert again["ok"] is False
    assert isinstance(again["error"], str) and again["error"]


# --- locked test 3 --------------------------------------------------------


def test_mirror_keeps_30_snapshots(tmp_path):
    db_path = tmp_path / "route-guide.db"
    _seed_route(db_path)
    target = tmp_path / "nas"

    returned: list[str] = []
    for _ in range(32):
        result = nas_mirror.mirror_now(str(db_path), str(tmp_path / "photos"), str(target))
        assert result["ok"] is True, result
        returned.append(result["snapshot"])

    snapshots = _snapshots(target)
    assert len(snapshots) == 30, [p.name for p in snapshots]

    # Names are unique even when runs land in the same second.
    names = [p.name for p in snapshots]
    assert len(set(names)) == 30
    assert all(SNAPSHOT_RE.match(name) for name in names)

    # The NEWEST 30 are kept: the kept set is exactly the last 30 names this
    # loop produced, and the two oldest are gone from disk. Without this a
    # wrong-end rotation (keep-oldest) passes every other assertion.
    assert names == sorted(returned)[-30:], (names, sorted(returned)[-30:])
    on_disk = {p.name for p in snapshots}
    assert returned[0] not in on_disk, returned[0]
    assert returned[1] not in on_disk, returned[1]


# --- review m1 (sixth test) -----------------------------------------------


def test_mirror_copies_photos_new_or_changed_only(tmp_path):
    """A second run into the SAME target copies 0 photos; a touched one copies 1.

    Pins `_mirror_photos`' size + 2 s mtime skip: without it every debounce
    run re-sends the whole photo tree over SMB (cost, not loss — but real).
    The modified copy keeps its byte length, so only the mtime tolerance can
    make the third run copy it.
    """
    db_path = tmp_path / "route-guide.db"
    _seed_route(db_path)

    photos_dir = tmp_path / "photos"
    (photos_dir / "7").mkdir(parents=True)
    src = photos_dir / "7" / "abc.jpg"
    src.write_bytes(b"photo-bytes-000001")
    target = tmp_path / "nas"

    first = nas_mirror.mirror_now(str(db_path), str(photos_dir), str(target))
    assert first["ok"] is True, first
    assert (first["photos_copied"], first["photos_total"]) == (1, 1), first
    mirrored = target / "photos" / "7" / "abc.jpg"
    assert mirrored.read_bytes() == b"photo-bytes-000001"

    # Same target, no change -> nothing re-copied (this is the skip).
    second = nas_mirror.mirror_now(str(db_path), str(photos_dir), str(target))
    assert second["ok"] is True, second
    assert (second["photos_copied"], second["photos_total"]) == (0, 1), second

    # Same length, mtime bumped 10 s (past the 2 s tolerance) -> exactly one copy.
    src.write_bytes(b"photo-bytes-000002")
    bumped = src.stat().st_mtime + 10
    os.utime(src, (bumped, bumped))

    third = nas_mirror.mirror_now(str(db_path), str(photos_dir), str(target))
    assert third["ok"] is True, third
    assert (third["photos_copied"], third["photos_total"]) == (1, 1), third
    assert mirrored.read_bytes() == b"photo-bytes-000002"


# --- locked test 4 --------------------------------------------------------


def _make_user(db_path: str, username: str, role: str) -> str:
    """Minimal local user+session (the conftest fixture is bound to its own DB)."""
    conn = db.connect(db_path)
    try:
        pw_hash, salt, n, r, p = auth.hash_password("local-password-123")
        cur = conn.execute(
            "INSERT INTO users(username, display_name, role, pw_hash, pw_salt, "
            "                  pw_n, pw_r, pw_p, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (username, username, role, pw_hash, salt, n, r, p, auth.utcnow_iso()),
        )
        token = auth.create_session(conn, cur.lastrowid)
        assert cur.lastrowid is not None
        conn.commit()
        return token
    finally:
        conn.close()


def test_health_mirror_enum(tmp_path):
    db_path = str(tmp_path / "route-guide.db")
    _seed_route(Path(db_path))
    target = tmp_path / "nas"

    with TestClient(main_module.create_app(db_path, mirror_target=str(target))) as client:
        state = client.app.state.mirror

        # Enabled but no successful mirror yet -> null (not "error").
        body = client.get("/api/health").json()
        assert body["mirror"] is None
        assert body["mirror_age_s"] is None
        assert body["ok"] is True

        # A fresh success -> ok.
        state.record_success({"snapshot": "route-guide-20261209T120000Z.db"})
        body = client.get("/api/health").json()
        assert body["mirror"] == "ok"
        assert isinstance(body["mirror_age_s"], int) and body["mirror_age_s"] >= 0

        # >24 h since the last success -> stale.
        state.record_success(now=datetime.now(timezone.utc) - timedelta(hours=25))
        body = client.get("/api/health").json()
        assert body["mirror"] == "stale"
        assert body["mirror_age_s"] >= 24 * 3600

        # A failure -> error, with only the enum in the payload.
        leak = r"\\192.168.50.28\AI\route-guide: [WinError 5] Access is denied"
        state.record_failure(leak)
        response = client.get("/api/health")
        body = response.json()
        assert body["mirror"] == "error"
        assert body["mirror"] in HEALTH_MIRROR_VALUES

        text = response.text
        assert "192.168.50.28" not in text
        assert "WinError" not in text
        assert "Access is denied" not in text

        # The sentinel failing means the mirror never started: still "error".
        state.record_sentinel_failure(leak.replace("route-guide", "sentinel"))
        body = client.get("/api/health").json()
        assert body["mirror"] == "error"
        assert "192.168.50.28" not in json.dumps(body)

        # POST /api/backup: admin-only, forces a run into the tmp target and
        # clears a recorded failure (a good run is proof the share is back).
        assert client.post("/api/backup").status_code == 401
        driver_token = _make_user(db_path, "driver1", "driver")
        denied = client.post(
            "/api/backup", headers={"Authorization": f"Bearer {driver_token}"}
        )
        assert denied.status_code == 403

        admin_token = _make_user(db_path, "admin1", "admin")
        forced = client.post(
            "/api/backup", headers={"Authorization": f"Bearer {admin_token}"}
        )
        assert forced.status_code == 200
        payload = forced.json()
        assert payload["ok"] is True, payload
        assert payload["error"] is None
        assert _snapshots(target), "forced backup wrote no snapshot"
        assert client.get("/api/health").json()["mirror"] == "ok"


# --- locked test 5 --------------------------------------------------------


def test_db_defaults_agree():
    """Task 6 carry-forward: the service and the CLIs must open ONE file.

    Implemented verbatim, `main` resolved `server/app/data/route-guide.db`
    while `manage` resolved `server/data/route-guide.db` — the service would
    serve an empty DB while `create-admin`/`print-session`/the seed import
    wrote the populated one. That looks exactly like data loss.
    """
    from_main = Path(main_module.DEFAULT_DB_PATH)
    from_manage = Path(manage.DEFAULT_DB_PATH)

    assert from_main.is_absolute()
    assert from_manage.is_absolute()
    assert from_main == from_manage
    assert from_main.resolve() == from_manage.resolve()
    assert from_main.name == "route-guide.db"
    assert from_main.parent.name == "data"
    assert from_main.parent.parent.name == "server"

    # And the module-level app (what uvicorn imports) does not wander off when
    # ROUTE_GUIDE_DB is unset. The launcher pins the env var; this pins the
    # code path behind it.
    if "ROUTE_GUIDE_DB" not in __import__("os").environ:
        assert Path(main_module.app.state.db_path).resolve() == from_main.resolve()
