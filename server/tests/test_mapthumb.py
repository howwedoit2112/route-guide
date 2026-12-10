"""Task 9 tests: OSM map thumbnails (mosaic, placeholder, approx band, cache).

Locked test names from the plan (lines 415-421). Tiles are always injected:
nothing here touches tile.openstreetmap.org, and the storage root is a
tmp_path via ROUTE_GUIDE_MAPTHUMBS so a test run can never write into
`server/data/mapthumbs/`.

Assertions read the rendered bytes back with Pillow, so a pass means real
JPEG pixels landed on disk — not that a function returned a non-empty blob.
"""

import io
import json

import pytest
from PIL import Image, ImageChops

from app import mapthumb

TILE = 256
EXPECTED_SIZE = (512, 512)


@pytest.fixture(autouse=True)
def thumb_root(tmp_path, monkeypatch):
    """Point the storage root at tmp and hand the path back to the test."""
    root = tmp_path / "mapthumbs"
    monkeypatch.setenv("ROUTE_GUIDE_MAPTHUMBS", str(root))
    return root


def _png(color, size=TILE):
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeFetcher:
    """Records every tile request; returns a distinct solid colour per tile."""

    def __init__(self):
        self.calls = []

    def __call__(self, z, x, y):
        self.calls.append((z, x, y))
        return _png(((x * 40) % 256, (y * 40) % 256, (z * 5) % 256))


def _location(conn, *, name="Powerline Jr.", address=None, lat=41.473762,
              lon=-85.909933, coords_source="pin", kind="farm"):
    cur = conn.execute(
        "INSERT INTO locations(kind, name, address, lat, lon, maps_link, "
        "                        coords_source, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (kind, name, address, lat, lon, None, coords_source, "2026-12-09T00:00:00Z",
         "2026-12-09T00:00:00Z"),
    )
    conn.commit()
    return cur.lastrowid


def _open(data):
    return Image.open(io.BytesIO(data))


def test_render_mocks_tiles_to_jpeg(conn, thumb_root):
    """Fake 256px tiles -> a real 512x512 JPEG on disk; exactly 4 fetches."""
    location_id = _location(conn)
    fetcher = FakeFetcher()

    data = mapthumb.render_or_load(conn, location_id, fetcher)

    assert data[:2] == b"\xff\xd8", "not a JPEG stream"
    img = _open(data)
    assert img.format == "JPEG"
    assert img.size == EXPECTED_SIZE
    assert len(fetcher.calls) == 4
    assert all(z == mapthumb.ZOOM for z, _, _ in fetcher.calls)

    # Two tiles cover 512px only when the window starts on a tile boundary.
    # Any uncovered strip shows the canvas background — the first smoke render
    # shipped one on the right edge, so this is pinned here.
    rgb = img.convert("RGB")
    for xy in ((4, 4), (507, 4), (4, 300), (507, 300)):
        assert rgb.getpixel(xy) != (40, 40, 40), f"uncovered canvas at {xy}"

    cached = thumb_root / f"{location_id}.jpg"
    assert cached.read_bytes() == data
    assert (thumb_root / f"{location_id}.jpg.meta").is_file()


def test_null_coords_placeholder(conn, thumb_root):
    """No coords -> placeholder card, same dimensions, fetch_tile never called."""
    location_id = _location(
        conn, name="Conrad", address="7551 E 200 S, Mill Creek, IN 46365",
        lat=None, lon=None, coords_source=None,
    )
    fetcher = FakeFetcher()

    data = mapthumb.render_or_load(conn, location_id, fetcher)

    assert fetcher.calls == []
    img = _open(data)
    assert img.format == "JPEG"
    assert img.size == EXPECTED_SIZE
    # Gray card: the corners are the placeholder background, not tile imagery.
    for xy in ((2, 2), (509, 2), (2, 250)):
        r, g, b = img.convert("RGB").getpixel(xy)
        assert abs(r - g) < 8 and abs(g - b) < 8, f"corner {xy} is not neutral"
    assert (thumb_root / f"{location_id}.jpg").is_file()


def test_osm_approx_gets_annotation(conn):
    """osm_approx output differs pixel-wise from a clean pin render of the same coords."""
    lat, lon = 43.1775314, -85.2527987
    pin_id = _location(conn, name="Greenville", lat=lat, lon=lon, coords_source="pin")
    approx_id = _location(conn, name="Greenville", lat=lat, lon=lon,
                          coords_source="osm_approx")

    pin_bytes = mapthumb.render_or_load(conn, pin_id, FakeFetcher())
    approx_bytes = mapthumb.render_or_load(conn, approx_id, FakeFetcher())

    assert pin_bytes != approx_bytes
    pin_img = _open(pin_bytes).convert("RGB")
    approx_img = _open(approx_bytes).convert("RGB")
    diff = ImageChops.difference(pin_img, approx_img)
    bbox = diff.getbbox()
    assert bbox is not None, "approx band left no trace"
    # The band is a wide strip, not a stray pixel.
    left, top, right, bottom = bbox
    assert (right - left) >= 400 and (bottom - top) >= 20
    assert top > 300, "annotation should sit low, clear of the map centre"


def test_cache_hit_skips_fetch(conn, thumb_root):
    """A second call serves the cached JPEG; the fresh fetcher is never touched."""
    location_id = _location(conn)
    first = FakeFetcher()
    assert len(mapthumb.render_or_load(conn, location_id, first)) > 0
    assert len(first.calls) == 4

    second = FakeFetcher()
    again = mapthumb.render_or_load(conn, location_id, second)

    assert second.calls == []
    assert again == (thumb_root / f"{location_id}.jpg").read_bytes()


def test_coords_change_regenerates(conn, thumb_root):
    """Changing lat invalidates the sidecar hash -> the tiles are fetched again."""
    location_id = _location(conn)
    mapthumb.render_or_load(conn, location_id, FakeFetcher())
    meta_path = thumb_root / f"{location_id}.jpg.meta"
    old_hash = json.loads(meta_path.read_text())["hash"]

    conn.execute(
        "UPDATE locations SET lat=?, lon=? WHERE id=?",
        (44.5, -85.909933, location_id),
    )
    conn.commit()

    refetch = FakeFetcher()
    mapthumb.render_or_load(conn, location_id, refetch)

    assert len(refetch.calls) == 4
    assert json.loads(meta_path.read_text())["hash"] != old_hash
