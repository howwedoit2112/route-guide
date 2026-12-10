"""Photo pipeline: size/pixel guards, orientation-safe re-encode, thumbnails,
uuid idempotency, and containment-checked storage paths.

Guard order is locked by the plan (Task 5) and the order is the point:

  1. `Content-Length` > 10 MB -> 413 before the multipart body is parsed
     (`content_length_exceeded`, enforced by the app middleware).
  2. chunked read with a running cap -> 413 even when the header is missing
     or lying (`read_upload`).
  3. Pillow `Image.open` + `verify` -> 415 on anything that is not an image.
  4. pixel cap (`size[0]*size[1] > MAX_PIXELS`) -> 413; a byte cap says
     nothing about pixels, and a small PNG can decode to a huge bitmap.
  5. `ImageOps.exif_transpose` BEFORE `convert("RGB")` — phone Orientation
     tags are otherwise dropped and every gate shot is served sideways.
  6. q85 JPEG re-encode stored as the "original": this is a server re-encode,
     not the uploaded bytes, and EXIF is deliberately stripped (farm GPS).
"""

import hashlib
import io
import os
import sqlite3
import uuid
from pathlib import Path

from PIL import Image, ImageOps

from app import auth

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000
THUMB_MAX = 400
ORIGINAL_QUALITY = 85
THUMB_QUALITY = 80
CHUNK_BYTES = 64 * 1024

HERE = Path(__file__).resolve().parent
DEFAULT_ROOT = HERE.parent / "data" / "photos"

PHOTO_FIELDS = (
    "id, stop_id, uploaded_by, path, thumb_path, caption, client_uuid, "
    "created_at, deleted"
)
# The API element never carries the storage-only `path`: /full and /sync omit
# it deliberately (test_routes_stops.py pins its absence), and the upload
# response must not invent a third photo shape. `thumb_path` is what a client
# needs — the routes take an id, never a path.
PHOTO_PAYLOAD_FIELDS = (
    "id", "stop_id", "uploaded_by", "thumb_path", "caption",
    "client_uuid", "created_at",
)


class PhotoRejected(Exception):
    """A guard rejected the photo; the endpoint renders `{error: code}`."""

    def __init__(self, status: int, code: str):
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


def storage_root() -> Path:
    """Storage root: `ROUTE_GUIDE_PHOTOS`, else `server/data/photos`."""
    configured = os.environ.get("ROUTE_GUIDE_PHOTOS")
    return Path(configured) if configured else DEFAULT_ROOT


def resolve_photo_path(rel: str) -> Path:
    """Join `rel` under the storage root, refusing anything that escapes it.

    Containment is checked after `resolve()`, so `..` segments, absolute
    paths, and Windows drive-relative paths are all caught before any open.
    """
    root = storage_root().resolve()
    candidate = (root / rel).resolve()
    if not candidate.is_relative_to(root):
        raise PhotoRejected(404, "not_found")
    return candidate


def content_length_exceeded(request) -> bool:
    """True when the declared body is over the cap (checked before parsing).

    This compares the **whole request body** — multipart boundaries, part
    headers, the `client_uuid`/`caption` fields and the file bytes together —
    to `MAX_BYTES`. That is the plan's literal rule ("Content-Length > 10 MB").

    `read_upload` below compares a different quantity: the **file bytes** only
    (the stored-bytes guard). They are different on purpose — this one is a
    cheap reject on the declared length, so a file a few hundred bytes under
    10 MB is still refused pre-parse while the running cap would have taken
    it. Neither number is a promise about the other.
    """
    raw = request.headers.get("content-length")
    if not raw:
        return False
    try:
        length = int(raw)
    except (TypeError, ValueError):
        return False
    return length > MAX_BYTES


def read_upload(upload) -> bytes:
    """Read an upload in chunks, aborting as soon as the running total exceeds
    the cap. Defense for a missing or lying Content-Length.

    Caveat: with no Content-Length (chunked) this runs *after* Starlette has
    already spooled the file part to a temp file — FastAPI parses forms before
    the handler, and `max_part_size` covers non-file fields only. Browser
    `fetch()` always sends a Content-Length, so the pre-parse guard is the
    normal path; a streaming guard is deferred to the PWA plan (controller
    ruling, Task 5 review Minor 6).
    """
    source = getattr(upload, "file", upload)
    chunks = []
    total = 0
    while True:
        chunk = source.read(CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_BYTES:
            raise PhotoRejected(413, "file_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def _row_payload(row) -> dict:
    return {name: row[name] for name in PHOTO_PAYLOAD_FIELDS}


def _load_rgb(data: bytes) -> Image.Image:
    """Validate, pixel-cap, re-orient, and flatten to RGB."""
    if len(data) > MAX_BYTES:
        raise PhotoRejected(413, "file_too_large")

    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        img = Image.open(io.BytesIO(data))
    except Image.DecompressionBombError:
        raise PhotoRejected(413, "too_many_pixels") from None
    except Exception:
        raise PhotoRejected(415, "not_an_image") from None

    if img.size[0] * img.size[1] > MAX_PIXELS:
        img.close()
        raise PhotoRejected(413, "too_many_pixels")

    # Orientation must be applied before the RGB conversion: converting first
    # keeps the sideways pixels and then the tag is gone.
    img = ImageOps.exif_transpose(img)
    try:
        rgb = img.convert("RGB")
    finally:
        img.close()
    return rgb


def save_photo(conn, stop_id: int, user_id: int, data: bytes,
               caption: str | None, client_uuid: str) -> dict:
    """Store one photo (original + thumb) and its row; idempotent on uuid.

    M8 rules: an active row with the same client_uuid from the same stop and
    uploader returns that row with no write; any other match is a 409 because
    a replayed uuid must not silently return someone else's photo. A hit on a
    soft-deleted row is excluded by the partial index, so a fresh insert wins.
    """
    client_uuid = (client_uuid or "").strip()
    if not client_uuid:
        raise PhotoRejected(400, "missing_fields")

    existing = conn.execute(
        f"SELECT {PHOTO_FIELDS} FROM photos WHERE client_uuid=? AND deleted=0",
        (client_uuid,),
    ).fetchone()
    if existing is not None:
        if existing["stop_id"] == stop_id and existing["uploaded_by"] == user_id:
            return _row_payload(existing)
        raise PhotoRejected(409, "uuid_conflict")

    rgb = _load_rgb(data)

    name = uuid.uuid4().hex
    rel = f"photos/{stop_id}/{name}.jpg"
    thumb_rel = f"photos/{stop_id}/{name}.thumb.jpg"
    original = resolve_photo_path(rel)
    thumb_path = resolve_photo_path(thumb_rel)
    original.parent.mkdir(parents=True, exist_ok=True)

    try:
        rgb.save(original, format="JPEG", quality=ORIGINAL_QUALITY)  # EXIF stripped
        thumb = rgb.copy()
        thumb.thumbnail((THUMB_MAX, THUMB_MAX), Image.Resampling.LANCZOS)
        thumb.save(thumb_path, format="JPEG", quality=THUMB_QUALITY)
    except Exception:
        # The original is written first, so a thumb failure would leave it
        # behind with no row referencing it. Clean the pair before re-raising;
        # a half-written thumb goes too.
        for path in (original, thumb_path):
            try:
                path.unlink()
            except OSError:
                pass
        raise
    finally:
        rgb.close()

    try:
        cur = conn.execute(
            "INSERT INTO photos(stop_id, uploaded_by, path, thumb_path, caption, "
            "                    client_uuid, created_at, deleted) "
            "VALUES (?,?,?,?,?,?,?,0)",
            (stop_id, user_id, rel, thumb_rel, caption, client_uuid,
             auth.utcnow_iso()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        # Lost a race against the same uuid; drop our orphan files and apply
        # the same idempotency rules to whatever row won.
        conn.rollback()
        for path in (original, thumb_path):
            try:
                path.unlink()
            except OSError:
                pass
        existing = conn.execute(
            f"SELECT {PHOTO_FIELDS} FROM photos WHERE client_uuid=? AND deleted=0",
            (client_uuid,),
        ).fetchone()
        if (existing is not None and existing["stop_id"] == stop_id
                and existing["uploaded_by"] == user_id):
            return _row_payload(existing)
        raise PhotoRejected(409, "uuid_conflict") from None

    row = conn.execute(
        f"SELECT {PHOTO_FIELDS} FROM photos WHERE id=?", (cur.lastrowid,)
    ).fetchone()
    return _row_payload(row)


def etag_for(data: bytes) -> str:
    return '"' + hashlib.sha256(data).hexdigest() + '"'
