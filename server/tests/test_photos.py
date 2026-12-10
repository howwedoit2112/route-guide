"""Task 5 tests: photo upload, thumbnails, guard order, uuid idempotency, serving.

Locked test names from the plan (lines 286-296). Assertions read the stored
files back with Pillow and count rows through /api/sync, so a passing test
means bytes actually landed on disk and exactly one photo row exists.

The block at the bottom is the Task 5 review round: it pins the soft-delete
tombstone, the pre-parse Content-Length guard, the serving contract, upload
auth at the endpoint, and orphan cleanup (mutants M5/M7 used to survive).
"""

import hashlib
import io

import pytest
from PIL import Image

from app import photos

# The 8 keys of a /api/sync photo element. test_routes_stops.py pins the same
# shape from the direct-DB side; these tests pin the write path end-to-end.
LOCK_SYNC_PHOTO_KEYS = {
    "id",
    "stop_id",
    "uploaded_by",
    "thumb_path",
    "caption",
    "client_uuid",
    "created_at",
    "deleted",
}

CACHE_CONTROL = "private, max-age=31536000, immutable"


def _hdr(user):
    return {"Authorization": f"Bearer {user['token']}"}


def _png(width=1200, height=800, mode="RGB"):
    buf = io.BytesIO()
    Image.new(mode, (width, height), (180, 90, 40) if mode == "RGB" else (10, 20, 30, 0)).save(
        buf, format="PNG"
    )
    return buf.getvalue()


def _cmyk_jpeg(width=600, height=400):
    buf = io.BytesIO()
    Image.new("CMYK", (width, height), (0, 120, 200, 10)).save(buf, format="JPEG")
    return buf.getvalue()


def _orientation6_jpeg(width=1200, height=800):
    """A landscape JPEG tagged Orientation=6 (rotate 90 CW on display)."""
    exif = Image.Exif()
    exif[274] = 6
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (30, 160, 90)).save(
        buf, format="JPEG", exif=exif
    )
    return buf.getvalue()


def _upload(client, user, stop_id, data, client_uuid, caption=None,
            filename="photo.png", content_type="image/png"):
    return client.post(
        f"/api/stops/{stop_id}/photos",
        files={"file": (filename, data, content_type)},
        data={"client_uuid": client_uuid, **({"caption": caption} if caption else {})},
        headers=_hdr(user),
    )


def _photo_rows(client, user, stop_id):
    resp = client.get("/api/sync", headers=_hdr(user))
    assert resp.status_code == 200, resp.text
    return [p for p in resp.json()["photos"] if p["stop_id"] == stop_id]


def _original_path(photo):
    """The stored original behind an upload response.

    The payload deliberately omits the storage-only `path` (same rule as the
    /full and /sync elements); original and thumb are server-generated
    siblings from one uuid, so the original is the thumb path minus its
    `.thumb` marker.
    """
    thumb = photos.resolve_photo_path(photo["thumb_path"])
    assert thumb.name.endswith(".thumb.jpg")
    return thumb.with_name(thumb.name[: -len(".thumb.jpg")] + ".jpg")


def _store_file_count():
    """Files under the storage root — the 'no orphan on disk' measure."""
    return len(list(photos.storage_root().rglob("*")))


def test_upload_png_creates_original_and_thumb(client, admin, stop):
    target = stop()
    resp = _upload(client, admin, target["stop_id"], _png(), "uuid-png-1", caption="Gate")
    assert resp.status_code == 201, resp.text
    photo = resp.json()["photo"]
    assert photo["caption"] == "Gate"
    # The upload response carries no storage `path`: /full and /sync omit it,
    # and a third shape would contradict a deliberately-expressed API rule.
    assert "path" not in photo

    original = _original_path(photo)
    thumb = photos.resolve_photo_path(photo["thumb_path"])
    assert original.is_file() and thumb.is_file()

    with Image.open(original) as img:
        assert img.format == "JPEG"
        assert img.size == (1200, 800)
    with Image.open(thumb) as img:
        assert img.format == "JPEG"
        assert max(img.size) <= 400

    rows = _photo_rows(client, admin, target["stop_id"])
    assert [row["id"] for row in rows] == [photo["id"]]


def test_same_client_uuid_is_idempotent(client, admin, stop):
    target = stop()
    first = _upload(client, admin, target["stop_id"], _png(), "uuid-dup-1")
    assert first.status_code == 201, first.text
    files_before = _store_file_count()
    second = _upload(client, admin, target["stop_id"], _png(), "uuid-dup-1")
    assert second.status_code == 201, second.text

    assert second.json()["photo"]["id"] == first.json()["photo"]["id"]
    rows = _photo_rows(client, admin, target["stop_id"])
    assert len(rows) == 1
    # A replay must not write a second pair of files either: a refactor that
    # wrote before the idempotency lookup would pass the row count and leak.
    assert _store_file_count() == files_before


def test_uuid_replay_other_stop_409(client, driver, admin, stop):
    first_target = stop()
    other_target = stop()
    resp = _upload(client, admin, first_target["stop_id"], _png(), "uuid-replay-1")
    assert resp.status_code == 201, resp.text

    # Different stop AND different driver: a replay must never hand back
    # the first driver's photo.
    replay = _upload(client, driver, other_target["stop_id"], _png(), "uuid-replay-1")
    assert replay.status_code == 409
    assert _photo_rows(client, admin, other_target["stop_id"]) == []


def test_oversize_rejected_413(client, admin, stop):
    target = stop()
    big = b"\x00" * (10 * 1024 * 1024 + 1)
    resp = _upload(
        client, admin, target["stop_id"], big, "uuid-big-1",
        filename="big.jpg", content_type="image/jpeg",
    )
    assert resp.status_code == 413

    # Same cap when the declared Content-Length cannot be trusted: the chunked
    # reader enforces the running total on its own.
    with pytest.raises(photos.PhotoRejected) as excinfo:
        photos.read_upload(io.BytesIO(b"\x00" * (photos.MAX_BYTES + 1)))
    assert excinfo.value.status == 413


def test_pixel_cap_rejected_413(client, admin, stop):
    target = stop()
    # Real 8000x8000 PNG (64 MP): header says 64 MP, bytes are tiny, the
    # pixel cap is what rejects it — a byte cap would wave this through.
    resp = _upload(client, admin, target["stop_id"], _png(8000, 8000), "uuid-mp-1")
    assert resp.status_code == 413
    assert _photo_rows(client, admin, target["stop_id"]) == []


def test_non_image_rejected_415(client, admin, stop):
    target = stop()
    resp = _upload(
        client, admin, target["stop_id"], b"not an image at all", "uuid-text-1",
        filename="notes.txt", content_type="text/plain",
    )
    assert resp.status_code == 415
    assert _photo_rows(client, admin, target["stop_id"]) == []


def test_cmyk_jpeg_converts(client, admin, stop):
    target = stop()
    resp = _upload(
        client, admin, target["stop_id"], _cmyk_jpeg(), "uuid-cmyk-1",
        filename="cmyk.jpg", content_type="image/jpeg",
    )
    assert resp.status_code == 201, resp.text
    photo = resp.json()["photo"]
    with Image.open(photos.resolve_photo_path(photo["thumb_path"])) as img:
        assert img.mode == "RGB"
    with Image.open(_original_path(photo)) as img:
        assert img.mode == "RGB"


def test_exif_orientation_applied(client, admin, stop):
    target = stop()
    resp = _upload(
        client, admin, target["stop_id"], _orientation6_jpeg(), "uuid-exif-1",
        filename="rotated.jpg", content_type="image/jpeg",
    )
    assert resp.status_code == 201, resp.text
    photo = resp.json()["photo"]
    with Image.open(_original_path(photo)) as img:
        # Orientation=6 means "rotate 90 CW": 1200x800 becomes 800x1200.
        # Untransposed code stores a sideways 1200x800.
        assert img.size == (800, 1200)
    with Image.open(photos.resolve_photo_path(photo["thumb_path"])) as img:
        assert img.height > img.width
        assert max(img.size) <= 400


def test_photo_get_requires_bearer(client, admin, stop):
    target = stop()
    resp = _upload(client, admin, target["stop_id"], _png(), "uuid-auth-1")
    assert resp.status_code == 201, resp.text
    photo = resp.json()["photo"]
    photo_id = photo["id"]

    assert client.get(f"/api/photos/{photo_id}").status_code == 401
    assert client.get(f"/api/photos/{photo_id}/thumb").status_code == 401

    got = client.get(f"/api/photos/{photo_id}", headers=_hdr(admin))
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/jpeg"
    assert got.headers["cache-control"] == CACHE_CONTROL
    assert len(got.headers["etag"].strip('"')) == 64
    assert got.content == _original_path(photo).read_bytes()

    thumb = client.get(f"/api/photos/{photo_id}/thumb", headers=_hdr(admin))
    assert thumb.status_code == 200
    assert thumb.content[:2] == b"\xff\xd8"  # JPEG SOI


def test_path_containment_rejects_traversal(client, admin, stop):
    with pytest.raises(photos.PhotoRejected) as excinfo:
        photos.resolve_photo_path("../outside.jpg")
    assert excinfo.value.status == 404

    # An absolute path is just as out of bounds, on either separator style.
    for absolute in ("C:/Windows/win.ini", "/etc/passwd",
                     "photos/../../outside.jpg"):
        with pytest.raises(photos.PhotoRejected):
            photos.resolve_photo_path(absolute)

    # The legitimate relative form still resolves inside the root.
    inside = photos.resolve_photo_path("photos/1/abc.jpg")
    assert inside.is_relative_to(photos.storage_root().resolve())


def test_driver_cannot_delete_others_photo(client, driver, admin, stop, conn):
    target = stop()
    resp = _upload(client, admin, target["stop_id"], _png(), "uuid-del-1")
    assert resp.status_code == 201, resp.text
    photo_id = resp.json()["photo"]["id"]

    assert client.delete(f"/api/photos/{photo_id}", headers=_hdr(driver)).status_code == 403
    assert client.get(f"/api/photos/{photo_id}", headers=_hdr(driver)).status_code == 200

    assert client.delete(f"/api/photos/{photo_id}", headers=_hdr(admin)).status_code == 200
    assert client.get(f"/api/photos/{photo_id}", headers=_hdr(admin)).status_code == 404

    # M-1: the DELETE must be a tombstone, not a row removal. A hard
    # `DELETE FROM photos` satisfies every assertion above and silently loses
    # the only signal a merge-only offline client ever gets about a delete.
    row = conn.execute(
        "SELECT deleted FROM photos WHERE id=?", (photo_id,)
    ).fetchone()
    assert row is not None, "the photos row must survive the delete"
    assert row["deleted"] == 1

    sync = client.get("/api/sync", headers=_hdr(admin))
    assert sync.status_code == 200, sync.text
    element = next(p for p in sync.json()["photos"] if p["id"] == photo_id)
    assert element["deleted"] == 1
    assert set(element) == LOCK_SYNC_PHOTO_KEYS
    assert "updated_at" not in element


# --- Task 5 review round: pre-parse guard, serving, upload auth, orphans ---

def test_oversize_malformed_multipart_rejected_before_parse(client, driver, stop):
    """M-2: the 413 comes from the Content-Length check, not from parsing.

    The body is 11 MB of non-multipart garbage: anything that parses first
    answers 400 "Invalid multipart data" or 422, and only the pre-parse
    middleware can answer 413 without reading it (mutant M5 flips this).
    """
    target = stop()
    body = b"not-a-multipart-body " * (11 * 1024 * 1024 // 21 + 1)
    assert len(body) > photos.MAX_BYTES

    resp = client.post(
        f"/api/stops/{target['stop_id']}/photos",
        content=body,
        headers={
            "Content-Type": "multipart/form-data; boundary=not-a-boundary",
            **_hdr(driver),
        },
    )
    assert resp.status_code == 413, resp.text
    assert resp.json() == {"error": "file_too_large"}
    assert _photo_rows(client, driver, target["stop_id"]) == []


def test_small_malformed_multipart_is_parsed_not_413(client, admin, stop):
    """Control for the discriminator above: under the cap the body is parsed.

    Same malformed shape, small body: the parser answers 400 "Invalid
    multipart data", which is exactly what the oversize payload gets when the
    pre-parse guard is gone. A 413 here would mean the guard fires on
    something other than the declared length.
    """
    target = stop()
    resp = client.post(
        f"/api/stops/{target['stop_id']}/photos",
        content=b"totally not a multipart body",
        headers={
            "Content-Type": "multipart/form-data; boundary=not-a-boundary",
            **_hdr(admin),
        },
    )
    assert resp.status_code != 413, resp.text
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == "Invalid multipart data."


def test_content_length_guard_ignores_non_photo_posts(client, admin):
    """M-2 scoping: the guard matches upload POSTs only, never every POST.

    An 11 MB JSON body to /api/resolve-link must reach the endpoint (200 with
    a `kind: "error"` envelope) — a widened middleware match would 413 it.
    """
    big = {"note": "x" * (11 * 1024 * 1024)}
    resp = client.post("/api/resolve-link", json=big, headers=_hdr(admin))
    assert resp.status_code != 413, resp.text
    assert resp.status_code == 200, resp.text
    assert resp.json()["kind"] == "error"


class _FakeRequest:
    def __init__(self, headers):
        self.headers = headers


def test_content_length_exceeded_header_matrix():
    """Unit pin for the guard itself: absent / junk / at cap / over cap."""
    cap = photos.MAX_BYTES
    assert photos.content_length_exceeded(_FakeRequest({})) is False
    assert photos.content_length_exceeded(_FakeRequest({"content-length": ""})) is False
    assert photos.content_length_exceeded(
        _FakeRequest({"content-length": "not-a-number"})
    ) is False
    assert photos.content_length_exceeded(
        _FakeRequest({"content-length": str(cap)})
    ) is False
    assert photos.content_length_exceeded(
        _FakeRequest({"content-length": str(cap + 1)})
    ) is True


def test_photo_serving_contract(client, admin, stop):
    """Minor 2: ETag is sha256(body), 304 echoes headers, query tokens die."""
    target = stop()
    resp = _upload(client, admin, target["stop_id"], _png(), "uuid-serve-1")
    assert resp.status_code == 201, resp.text
    photo_id = resp.json()["photo"]["id"]

    original = client.get(f"/api/photos/{photo_id}", headers=_hdr(admin))
    assert original.status_code == 200
    body = original.content
    expected_etag = '"' + hashlib.sha256(body).hexdigest() + '"'
    assert original.headers["etag"] == expected_etag
    assert original.headers["cache-control"] == CACHE_CONTROL

    thumb = client.get(f"/api/photos/{photo_id}/thumb", headers=_hdr(admin))
    assert thumb.status_code == 200
    assert thumb.headers["etag"] == '"' + hashlib.sha256(thumb.content).hexdigest() + '"'
    assert thumb.headers["cache-control"] == CACHE_CONTROL
    assert thumb.content != body  # the two routes serve different files

    fresh = client.get(
        f"/api/photos/{photo_id}",
        headers={**_hdr(admin), "If-None-Match": expected_etag},
    )
    assert fresh.status_code == 304
    assert fresh.content == b""
    assert fresh.headers["etag"] == expected_etag
    assert fresh.headers["cache-control"] == CACHE_CONTROL

    # Never token-in-query (it would land in Cloudflare and access logs).
    assert client.get(
        f"/api/photos/{photo_id}?token={admin['token']}"
    ).status_code == 401
    assert client.get(
        f"/api/photos/{photo_id}/thumb?token={admin['token']}"
    ).status_code == 401
    ignored = client.get(f"/api/photos/{photo_id}?token=bogus", headers=_hdr(admin))
    assert ignored.status_code == 200
    assert ignored.content == body


def test_driver_upload_201_and_missing_bearer_401(client, driver, stop):
    """Minor 3: spec Goal 2 — every authenticated driver uploads."""
    target = stop()
    resp = _upload(client, driver, target["stop_id"], _png(), "uuid-goal2-1")
    assert resp.status_code == 201, resp.text

    anonymous = client.post(
        f"/api/stops/{target['stop_id']}/photos",
        files={"file": ("photo.png", _png(), "image/png")},
        data={"client_uuid": "uuid-anon-1"},
    )
    assert anonymous.status_code == 401, anonymous.text

    rows = _photo_rows(client, driver, target["stop_id"])
    assert [row["id"] for row in rows] == [resp.json()["photo"]["id"]]
    assert set(rows[0]) == LOCK_SYNC_PHOTO_KEYS


def test_thumb_write_failure_leaves_no_orphan_files(client, admin, stop, monkeypatch):
    """Minor 8: a failed thumb write must not strand the stored original."""
    target = stop()
    files_before = _store_file_count()
    real_save = Image.Image.save

    def failing_save(self, fp, *args, **kwargs):
        if str(fp).endswith(".thumb.jpg"):
            raise OSError("simulated disk full")
        return real_save(self, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", failing_save)
    with pytest.raises(OSError):
        _upload(client, admin, target["stop_id"], _png(), "uuid-orphan-1")

    # Both files gone (the original is written first) and no row was made.
    assert _store_file_count() == files_before
    assert _photo_rows(client, admin, target["stop_id"]) == []
