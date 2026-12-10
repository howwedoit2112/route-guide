"""Task 9 fix round: the `/api/locations/{id}/map-thumb` HTTP contract.

These pin what the client will consume: 401 for an anonymous call, a 404
`not_found` envelope for a bad id, a week-cacheable `image/jpeg` for a valid
token, and a 502 that writes nothing to the cache. Tiles are injected and the
storage root is a tmp_path, so no case here touches tile.openstreetmap.org or
`server/data/mapthumbs/`.
"""

import io

import pytest
from PIL import Image

from app import mapthumb


@pytest.fixture(autouse=True)
def thumb_root(tmp_path, monkeypatch):
    """Point the storage root at tmp for every test in this module."""
    root = tmp_path / "mapthumbs"
    monkeypatch.setenv("ROUTE_GUIDE_MAPTHUMBS", str(root))
    return root


def _auth(user):
    return {"Authorization": f"Bearer {user['token']}"}


def _png(color, size=256):
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format="PNG")
    return buf.getvalue()


class RecordingFetcher:
    """Records tile requests; returns a distinct solid colour per tile."""

    def __init__(self):
        self.calls = []

    def __call__(self, z, x, y):
        self.calls.append((z, x, y))
        return _png(((x * 40) % 256, (y * 40) % 256, (z * 5) % 256))


@pytest.fixture
def powerline(client, admin):
    """A real location row (Powerline Jr.'s coords), created through the API."""
    resp = client.post(
        "/api/locations",
        json={
            "kind": "farm",
            "name": "Powerline Jr.",
            "lat": 41.473762,
            "lon": -85.909933,
            "coords_source": "pin",
        },
        headers=_auth(admin),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["location"]


def test_mapthumb_endpoint_anonymous_401(client, powerline):
    """No token: 401, and the tile renderer is never reached."""
    resp = client.get(f"/api/locations/{powerline['id']}/map-thumb")

    assert resp.status_code == 401
    assert resp.json() == {"detail": "unauthorized"}


def test_mapthumb_endpoint_unknown_location_404(client, driver):
    """A real token but no such row: 404 with the `not_found` envelope."""
    resp = client.get("/api/locations/9999/map-thumb", headers=_auth(driver))

    assert resp.status_code == 404
    assert resp.json() == {"error": "not_found"}


def test_mapthumb_endpoint_returns_cached_jpeg(client, driver, powerline,
                                               thumb_root, monkeypatch):
    """Driver token -> 200 image/jpeg, week cache header, real 512x512 JPEG."""
    fetcher = RecordingFetcher()
    monkeypatch.setattr(mapthumb, "fetch_osm_tile", fetcher)

    resp = client.get(
        f"/api/locations/{powerline['id']}/map-thumb", headers=_auth(driver)
    )

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.headers["cache-control"] == "private, max-age=604800"
    assert resp.content[:2] == b"\xff\xd8", "not a JPEG stream"

    img = Image.open(io.BytesIO(resp.content))
    assert img.format == "JPEG"
    assert img.size == (512, 512)

    assert len(fetcher.calls) == 4
    assert all(z == 15 for z, _, _ in fetcher.calls)
    cached = thumb_root / f"{powerline['id']}.jpg"
    assert cached.read_bytes() == resp.content
    assert (thumb_root / f"{powerline['id']}.jpg.meta").is_file()


def test_mapthumb_endpoint_fetch_failure_502_not_cached(client, driver,
                                                        powerline, thumb_root,
                                                        monkeypatch):
    """TileFetchFailed -> 502 `tile_fetch_failed` and nothing cached.

    A transient outage must never be frozen into the cache: neither the jpg,
    its sidecar, nor a stray temp file may survive the failure.
    """

    def boom(z, x, y):
        raise mapthumb.TileFetchFailed(f"{z}/{x}/{y}: down")

    monkeypatch.setattr(mapthumb, "fetch_osm_tile", boom)

    resp = client.get(
        f"/api/locations/{powerline['id']}/map-thumb", headers=_auth(driver)
    )

    assert resp.status_code == 502
    assert resp.json() == {"error": "tile_fetch_failed"}
    assert not (thumb_root / f"{powerline['id']}.jpg").exists()
    assert not (thumb_root / f"{powerline['id']}.jpg.meta").exists()
    assert list(thumb_root.glob("*")) == [], "a failed render left cache debris"
