"""Task 1: the API origin serves the PWA public root.

Pins (plan Serving section, M2, I5):

- the mount serves **`pwa/public`** (shipping files only), never the whole
  `pwa/` tree (C1: tests/tools/keystore/APKs must be structurally unreachable);
- API routes and `/docs` win over the mount, and the client's 405 trap
  (`POST` to an unknown path) answers JSON, not a static 404 page;
- CSP `default-src 'self'` rides mount-served responses only — Swagger at
  `/docs` stays exempt so it can load;
- `.webmanifest` MIME is `application/manifest+json` (native on Python 3.14.9,
  M1 — the `mimetypes.add_type` call in `app.main` is harmless insurance, this
  test pins the served header either way).

`test_root_serves_index_html` deliberately does NOT assert the placeholder copy:
Task 2 replaces `pwa/public/index.html` and this test must keep passing.
"""

import io
from pathlib import Path

import pytest
from PIL import Image

from app import mapthumb

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVED_ROOT = REPO_ROOT / "pwa" / "public"


def _auth(user):
    return {"Authorization": f"Bearer {user['token']}"}


def _png(color, size=256):
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def thumb_root(tmp_path, monkeypatch):
    """Keep map-thumb renders (and their tile fetches) out of prod storage."""
    monkeypatch.setenv("ROUTE_GUIDE_MAPTHUMBS", str(tmp_path / "mapthumbs"))


def test_root_serves_index_html(client):
    """`/` is the app shell: 200 + text/html — not the placeholder copy (M2)."""
    resp = client.get("/")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "<html" in resp.text.lower()


def test_manifest_mime_registered(client):
    """The manifest is served as application/manifest+json (M1)."""
    resp = client.get("/manifest.webmanifest")

    assert resp.status_code == 200
    assert resp.headers["content-type"].split(";")[0].strip() == (
        "application/manifest+json"
    )


def test_api_routes_win_over_mount(client):
    """Mount insertion order: API routes win; unmatched API paths stay JSON.

    `GET /api/nope` is a JSON 404 (StaticFiles raises `HTTPException`, FastAPI
    renders the envelope — M2), and `POST /api/nope` is the 405 trap the
    client's queue treats as terminal (I5.3).
    """
    assert client.get("/api/health").status_code == 200

    missing = client.get("/api/nope")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Not Found"}
    assert missing.headers["content-type"].startswith("application/json")

    wrong_verb = client.post("/api/nope")
    assert wrong_verb.status_code == 405


def test_mapthumb_still_served(client, admin, driver, monkeypatch):
    """The mount did not shadow the authenticated map-thumb endpoint."""
    fetcher = lambda z, x, y: _png(((x * 40) % 256, (y * 40) % 256, 30))  # noqa: E731
    monkeypatch.setattr(mapthumb, "fetch_osm_tile", fetcher)

    created = client.post(
        "/api/locations",
        json={
            "kind": "farm",
            "name": "PWA mount farm",
            "lat": 41.473762,
            "lon": -85.909933,
            "coords_source": "pin",
        },
        headers=_auth(admin),
    )
    assert created.status_code == 201, created.text
    location_id = created.json()["location"]["id"]

    resp = client.get(f"/api/locations/{location_id}/map-thumb", headers=_auth(driver))

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"


def test_missing_asset_404(client):
    """A missing static asset is a 404, not an index.html fallback."""
    assert client.get("/nope.js").status_code == 404


def test_wellknown_dir_served(client):
    """Dot-directories are served: /.well-known/assetlinks.json (TWA)."""
    resp = client.get("/.well-known/assetlinks.json")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")


def test_repo_tree_not_served(client):
    """C1: everything outside `pwa/public` is unreachable — and falsifiable.

    The four real paths do not exist on disk at Task-1 time, so the test mints
    canaries: one under `pwa/tests/` (must 404 — catches a `pwa/`-wide mount)
    and one under `pwa/public/` (must 200 — proves the mount is live, so the
    404s above are not vacuous).
    """
    for path in (
        "/tests/fixtures/x.json",
        "/tools/make_icons.py",
        "/dist/x.apk",
        "/keystore/x",
    ):
        assert client.get(path).status_code == 404, path

    hidden = REPO_ROOT / "pwa" / "tests" / "canary.txt"
    served = SERVED_ROOT / "canary.txt"
    hidden.parent.mkdir(parents=True, exist_ok=True)
    SERVED_ROOT.mkdir(parents=True, exist_ok=True)
    try:
        hidden.write_text("must never be served\n", encoding="utf-8")
        served.write_text("served-root canary\n", encoding="utf-8")

        assert client.get("/tests/canary.txt").status_code == 404
        served_resp = client.get("/canary.txt")
        assert served_resp.status_code == 200
        assert "served-root canary" in served_resp.text
    finally:
        hidden.unlink(missing_ok=True)
        served.unlink(missing_ok=True)


def test_csp_header_on_static_only(client):
    """XSS exfil control: CSP on mount-served responses only (security #6).

    Exempt set is **path-segment** matched: the JSON API and FastAPI's own docs
    surface (`/docs`, `/redoc`, `/openapi.json` — Swagger/ReDoc load their
    bundles from a CDN) stay CSP-free, while `/apifoo` — not under `/api` — must
    carry the header. That near-miss pins the segment-boundary rule: a bare
    string-prefix match would silently exempt every `/api*` file.

    Cache-Control rides the SAME surface: the shell is served from disk, so a
    stale `/ui.js` held by a browser/edge after a deploy keeps a broken app
    alive. `no-cache` forces revalidation (cheap ETag 304 at the local origin);
    the JSON API keeps whatever caching semantics it owns (none — header
    absent), and `/`/`/sw.js`/`/ui.js` must all say `no-cache`.
    """
    static = client.get("/")
    assert static.headers["content-security-policy"] == "default-src 'self'"

    for path in ("/", "/sw.js", "/ui.js"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers.get("cache-control") == "no-cache", path

    for path in ("/api/health", "/docs", "/redoc", "/openapi.json"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert "content-security-policy" not in resp.headers, path
        assert "cache-control" not in resp.headers, path

    # No such file — 404 rendered through the mount — but still static-mount
    # territory, so the header must ride it.
    near_miss = client.get("/apifoo")
    assert near_miss.status_code == 404
    assert near_miss.headers["content-security-policy"] == "default-src 'self'"
    assert near_miss.headers.get("cache-control") == "no-cache"
