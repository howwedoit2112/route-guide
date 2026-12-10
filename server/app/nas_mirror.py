"""NAS mirror: `VACUUM INTO` snapshots + photo files, with a never-raising API.

Why a separate connection: `VACUUM INTO` needs a read transaction over the
whole file. The request-path connections are short-lived, but a snapshot can
still land next to a writer, and a lock error there must not be swallowed into
a permanent "mirror failed" state. So this module opens its **own** connection
with `busy_timeout=5000` (`VACUUM` takes the write lock only at the end).

Contract (plan Task 7):

    mirror_now(db_path, photos_dir, target) -> {"ok": bool, "error": str|None}

It never raises. A dead share, a locked database, a full disk — all of them
come back as `ok=False` with the reason in `error` (and in `last-mirror.json`
plus the server log; never in `/api/health`, which is enum-only).

Two deliberate exclusions:

- `mapthumbs/` is a regenerable cache, not data. Mirroring it would make a
  later rebuild look like the NAS lost files. It is skipped even if present,
  and `last-mirror.json` says so.
- Deletions are not propagated: the share keeps history (a deleted photo or an
  old snapshot stays until rotation prunes it).
"""

import json
import logging
import os
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("route_guide.mirror")

KEEP_SNAPSHOTS = 30
MANIFEST_NAME = "last-mirror.json"
SNAPSHOT_PREFIX = "route-guide-"
BACKUP_DIR = "backup"
PHOTOS_DIR = "photos"
SENTINEL_PREFIX = ".route-guide-sentinel-"
CACHE_DIRS = frozenset({"mapthumbs"})
STALE_AFTER_S = 24 * 3600
MTIME_TOLERANCE_S = 2.0  # SMB timestamps are coarse; a copy must not re-copy

MAPTHUMBS_NOTE = (
    "mapthumbs/ is deliberately NOT mirrored: it is a regenerable cache, not "
    "data. A rebuild must not look like data loss."
)


# --- helpers --------------------------------------------------------------

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds")


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _snapshot_name(backup_dir: Path, now: datetime) -> str:
    """Compact, sortable, unique UTC name: route-guide-<ts>[us]Z.db.

    Microseconds keep 32 runs in the same second distinct (rotation tests and
    an impatient admin hammering /api/backup); the `-NNN` suffix is only a
    belt-and-braces guard against a clock that does not advance.
    """
    base = f"{SNAPSHOT_PREFIX}{now.strftime('%Y%m%dT%H%M%S%f')}Z"
    candidate = base + ".db"
    counter = 1
    while (backup_dir / candidate).exists():
        candidate = f"{base}-{counter:03d}.db"
        counter += 1
    return candidate


def _rotate(backup_dir: Path, keep: int = KEEP_SNAPSHOTS) -> list[str]:
    """Keep the newest `keep` snapshots; return the names removed.

    Names are chronological for the fixed-width timestamp form, so a plain
    name sort is the age order — no mtime trust on a network share.
    """
    names = sorted(p.name for p in backup_dir.glob(f"{SNAPSHOT_PREFIX}*.db"))
    doomed = names[:-keep] if keep > 0 else names
    for name in doomed:
        try:
            (backup_dir / name).unlink()
        except OSError as exc:  # pragma: no cover - share hiccup
            logger.warning("mirror: could not rotate %s: %s", name, _describe(exc))
    return doomed


def _vacuum_into(db_path: Path, snapshot: Path) -> None:
    """Snapshot the live database with its own short-lived connection."""
    if not db_path.exists():
        raise FileNotFoundError(f"database not found: {db_path}")
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("VACUUM INTO ?", (str(snapshot),))
    finally:
        conn.close()
    if not snapshot.exists() or snapshot.stat().st_size == 0:
        raise OSError(f"snapshot is empty: {snapshot}")


def _mirror_photos(photos_dir: Path, target: Path) -> tuple[int, int, list[str]]:
    """Copy new/changed photos; returns (copied, total, failures).

    A missing `photos/` (production has none yet) is not an error, and a
    missing `mapthumbs/` cannot be: it is skipped when present.
    """
    if not photos_dir.is_dir():
        return 0, 0, []

    dst_root = target / PHOTOS_DIR
    copied = total = 0
    failures: list[str] = []
    for src in photos_dir.rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(photos_dir)
        if any(part.lower() in CACHE_DIRS for part in rel.parts):
            continue
        total += 1
        dst = dst_root / rel
        try:
            src_stat = src.stat()
            if dst.exists():
                dst_stat = dst.stat()
                if (dst_stat.st_size == src_stat.st_size
                        and abs(dst_stat.st_mtime - src_stat.st_mtime) <= MTIME_TOLERANCE_S):
                    continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1
        except OSError as exc:
            failures.append(f"{rel.as_posix()}: {_describe(exc)}")
            logger.warning("mirror: photo copy failed for %s: %s", rel.as_posix(), _describe(exc))
    return copied, total, failures


def _write_manifest(target: Path, payload: dict) -> None:
    target.mkdir(parents=True, exist_ok=True)
    tmp = target / (MANIFEST_NAME + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target / MANIFEST_NAME)


# --- public API -----------------------------------------------------------

def mirror_now(db_path: str, photos_dir: str, target: str) -> dict:
    """Snapshot the DB and copy photos into `target`; never raises."""
    now = _utcnow()
    result = {
        "ok": False,
        "error": None,
        "finished_at": None,
        "snapshot": None,
        "photos_copied": 0,
        "photos_total": 0,
    }
    try:
        db_file = Path(db_path)
        src_photos = Path(photos_dir)
        root = Path(target)

        backup_dir = root / BACKUP_DIR
        backup_dir.mkdir(parents=True, exist_ok=True)

        name = _snapshot_name(backup_dir, now)
        _vacuum_into(db_file, backup_dir / name)
        result["snapshot"] = name

        rotated = _rotate(backup_dir)
        if rotated:
            logger.info("mirror: rotated out %d snapshot(s)", len(rotated))

        copied, total, failures = _mirror_photos(src_photos, root)
        result["photos_copied"] = copied
        result["photos_total"] = total

        if failures:
            raise OSError(
                f"{len(failures)} photo file(s) failed to copy (see server log): "
                + "; ".join(failures[:5])
            )

        result["ok"] = True
        logger.info(
            "mirror: ok -> %s (%s, %d/%d photo(s) copied)",
            root, name, copied, total,
        )
    except Exception as exc:  # noqa: BLE001 - the contract is "never raises"
        result["ok"] = False
        result["error"] = _describe(exc)
        logger.error("mirror: FAILED -> %s: %s", target, _describe(exc))

    result["finished_at"] = _iso(_utcnow())

    manifest = dict(result)
    manifest["target"] = str(target)
    manifest["keep_snapshots"] = KEEP_SNAPSHOTS
    manifest["mirrored_at"] = result["finished_at"]
    manifest["mapthumbs"] = MAPTHUMBS_NOTE
    try:
        _write_manifest(Path(target), manifest)
    except Exception as exc:  # noqa: BLE001
        logger.error("mirror: could not write %s: %s", MANIFEST_NAME, _describe(exc))
        if result["ok"]:
            result["ok"] = False
            result["error"] = f"manifest write failed: {_describe(exc)}"

    return result


def check_sentinel(target: str) -> tuple[bool, str | None]:
    """Write + read back + delete a file under `target`; (ok, error).

    Runs before the mirror thread is enabled: the two-place rule must never
    silently not exist. A failure keeps the mirror disabled (health: "error")
    so the operator sees it on the first request instead of weeks later.
    """
    root = Path(target)
    probe = root / f"{SENTINEL_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}"
    token = uuid.uuid4().hex
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe.write_text(token, encoding="utf-8")
        read_back = probe.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"sentinel write/read failed under {root}: {_describe(exc)}"
    finally:
        try:
            probe.unlink()
        except OSError:
            pass

    if read_back != token:
        return False, f"sentinel read-back mismatch under {root}"
    return True, None


# --- health state + debounced thread -------------------------------------

class MirrorState:
    """What `/api/health` reads: an enum plus an age, nothing else."""

    def __init__(self, target: str | None = None, enabled: bool = True):
        self.target = target
        self.enabled = bool(enabled)
        self.sentinel_ok = False
        self.last_ok_at: datetime | None = None
        self.last_error: str | None = None
        self.last_snapshot: str | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # -- state transitions

    def record_success(self, result: dict | None = None,
                       now: datetime | None = None) -> None:
        with self._lock:
            self.last_ok_at = now or _utcnow()
            self.last_error = None
            self.sentinel_ok = True
            snapshot = (result or {}).get("snapshot")
            if snapshot:
                self.last_snapshot = snapshot

    def record_failure(self, error: str, now: datetime | None = None) -> None:
        with self._lock:
            self.last_error = str(error)

    def record_sentinel_failure(self, error: str) -> None:
        """The target is not writable: the mirror never starts."""
        with self._lock:
            self.sentinel_ok = False
            self.last_error = str(error)

    def seed_from_manifest(self) -> None:
        """Carry the last run's outcome across a restart (no false green)."""
        if not self.target:
            return
        path = Path(self.target) / MANIFEST_NAME
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        with self._lock:
            if data.get("ok"):
                finished = data.get("finished_at")
                if finished:
                    try:
                        self.last_ok_at = datetime.fromisoformat(finished)
                    except ValueError:
                        pass
                self.last_error = None
            elif data.get("error"):
                self.last_error = str(data["error"])

    # -- public view

    def status(self, now: datetime | None = None) -> str | None:
        """The `/api/health` mirror enum. Precedence, in order:

        - disabled -> `None` (the thread never runs; `/api/backup` says
          `mirror_disabled`);
        - `last_error` set, or the sentinel never passed -> `"error"` —
          **error wins even when the last success was moments ago** (a failed
          run after a good one must not read green);
        - enabled, no success yet -> `None`;
        - else `"ok"`, or `"stale"` when the last success is older than
          `STALE_AFTER_S`.

        A failed run does not move `last_ok_at`, so after one `mirror_age_s`
        reports the age of the last **success** (which is also what `stale`
        is measured from).
        """
        with self._lock:
            if not self.enabled:
                return None
            if not self.sentinel_ok or self.last_error:
                return "error"
            if self.last_ok_at is None:
                return None
            age = ((now or _utcnow()) - self.last_ok_at).total_seconds()
            return "stale" if age > STALE_AFTER_S else "ok"

    def age_s(self, now: datetime | None = None) -> int | None:
        with self._lock:
            if not self.enabled or self.last_ok_at is None:
                return None
            return max(0, int(((now or _utcnow()) - self.last_ok_at).total_seconds()))

    # -- background thread

    def start(self, db_path: str, photos_dir: str,
              poll_s: float = 5.0, debounce_s: float = 30.0) -> None:
        """Debounced mirror: fire `debounce_s` after the last observed write."""
        if not self.enabled:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            args=(db_path, photos_dir, poll_s, debounce_s),
            name="route-guide-mirror",
            daemon=True,
        )
        self._thread.start()
        logger.info("mirror: thread started for %s", self.target)

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)

    @staticmethod
    def _newest_stamp(db_path: str, photos_dir: str) -> float:
        """Latest write stamp we can see without opening the DB.

        The `-wal` file matters: connections run in WAL mode, so writes land
        there and the main file's mtime only moves at a checkpoint. Polling
        only `route-guide.db` would debounce off a file that never changes.
        """
        stamp = 0.0
        for candidate in (db_path, db_path + "-wal", photos_dir):
            try:
                stamp = max(stamp, os.stat(candidate).st_mtime)
            except OSError:
                continue
        return stamp

    def _loop(self, db_path: str, photos_dir: str,
              poll_s: float, debounce_s: float) -> None:
        last_seen = self._newest_stamp(db_path, photos_dir)
        pending_since: float | None = None
        while not self._stop.wait(poll_s):
            stamp = self._newest_stamp(db_path, photos_dir)
            if stamp != last_seen:
                last_seen = stamp
                pending_since = _monotonic()
                continue
            if pending_since is not None and _monotonic() - pending_since >= debounce_s:
                pending_since = None
                result = mirror_now(db_path, photos_dir, self.target or "")
                if result.get("ok"):
                    self.record_success(result)
                else:
                    self.record_failure(result.get("error") or "mirror failed")
                last_seen = self._newest_stamp(db_path, photos_dir)


def _monotonic() -> float:
    return time.monotonic()
