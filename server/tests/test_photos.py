"""Task 5 tests: photo upload, thumbnails, guard order, uuid idempotency, serving.

Locked test names from the plan (lines 286-296). Assertions read the stored
files back with Pillow and count rows through /api/sync, so a passing test
means bytes actually landed on disk and exactly one photo row exists.
"""

import io

import pytest
from PIL import Image

from app import photos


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


def test_upload_png_creates_original_and_thumb(client, admin, stop):
    target = stop()
    resp = _upload(client, admin, target["stop_id"], _png(), "uuid-png-1", caption="Gate")
    assert resp.status_code == 201, resp.text
    photo = resp.json()["photo"]
    assert photo["caption"] == "Gate"

    original = photos.resolve_photo_path(photo["path"])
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
    second = _upload(client, admin, target["stop_id"], _png(), "uuid-dup-1")
    assert second.status_code == 201, second.text

    assert second.json()["photo"]["id"] == first.json()["photo"]["id"]
    rows = _photo_rows(client, admin, target["stop_id"])
    assert len(rows) == 1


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
    with Image.open(photos.resolve_photo_path(photo["path"])) as img:
        assert img.mode == "RGB"


def test_exif_orientation_applied(client, admin, stop):
    target = stop()
    resp = _upload(
        client, admin, target["stop_id"], _orientation6_jpeg(), "uuid-exif-1",
        filename="rotated.jpg", content_type="image/jpeg",
    )
    assert resp.status_code == 201, resp.text
    photo = resp.json()["photo"]
    with Image.open(photos.resolve_photo_path(photo["path"])) as img:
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
    photo_id = resp.json()["photo"]["id"]

    assert client.get(f"/api/photos/{photo_id}").status_code == 401
    assert client.get(f"/api/photos/{photo_id}/thumb").status_code == 401

    got = client.get(f"/api/photos/{photo_id}", headers=_hdr(admin))
    assert got.status_code == 200
    assert got.headers["content-type"] == "image/jpeg"
    assert got.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert len(got.headers["etag"].strip('"')) == 64
    assert got.content == photos.resolve_photo_path(
        resp.json()["photo"]["path"]
    ).read_bytes()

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


def test_driver_cannot_delete_others_photo(client, driver, admin, stop):
    target = stop()
    resp = _upload(client, admin, target["stop_id"], _png(), "uuid-del-1")
    assert resp.status_code == 201, resp.text
    photo_id = resp.json()["photo"]["id"]

    assert client.delete(f"/api/photos/{photo_id}", headers=_hdr(driver)).status_code == 403
    assert client.get(f"/api/photos/{photo_id}", headers=_hdr(driver)).status_code == 200

    assert client.delete(f"/api/photos/{photo_id}", headers=_hdr(admin)).status_code == 200
    assert client.get(f"/api/photos/{photo_id}", headers=_hdr(admin)).status_code == 404
