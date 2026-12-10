"""Location map thumbnails: a 2x2 OSM tile mosaic, a placeholder card, and a cache.

The image is the server half of the spec's "saved static map thumbnail" layer.
Three rules shape this module:

  1. **A missing coordinate is never guessed.** `lat`/`lon` NULL renders a
     Pillow-drawn placeholder card (name + address on gray) and never touches
     the network. The yard, Conrad and Shuler are the real cases.
  2. **An approximation must look like one (I10).** At zoom 15 a 2x2 mosaic
     spans roughly 1.8 km, so a town-level pin presented as the campus would
     send a relief driver to the wrong gate. `coords_source='osm_approx'`
     gets the mosaic **plus** an "approx — verify on site" band baked into the
     pixels; only `pin`-sourced coords render clean.
  3. **The cache is a cache.** `mapthumbs/<location_id>.jpg` plus a
     `<location_id>.jpg.meta` sidecar holding the hash of everything the render
     depends on; a hit is reused verbatim, anything else re-renders. Writes are
     atomic (temp file + `os.replace`, the `nas_mirror` pattern) and a failed
     tile fetch caches nothing.

Tiles are fetched on demand from `tile.openstreetmap.org` with a descriptive
User-Agent and `© OpenStreetMap contributors` baked into every mosaic, per the
OSM tile usage policy: modest on-demand use, attribution, no bulk downloads.
`fetch_tile(z, x, y) -> bytes` is injectable so tests never leave the process.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ZOOM = 15
TILE = 256
MOSAIC_TILES = 2
SIZE = TILE * MOSAIC_TILES  # 512
JPEG_QUALITY = 85
MAX_LAT = 85.05112878

ATTRIBUTION = "© OpenStreetMap contributors"
APPROX_BAND = "approx — verify on site"
PLACEHOLDER_NOTE = "no map location"

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = (
    "route-guide/1.0 (on-demand stop thumbnails; "
    "+https://routes.trihardgaming.com)"
)
FETCH_TIMEOUT = 15.0

HERE = Path(__file__).resolve().parent
DEFAULT_ROOT = HERE.parent / "data" / "mapthumbs"

BG = (108, 108, 108)
INK = (245, 245, 245)
MUTED = (205, 205, 205)
BAND_BG = (255, 193, 7)
BAND_INK = (32, 32, 32)
ATTR_BG = (0, 0, 0)


class TileFetchFailed(Exception):
    """A tile could not be fetched/decoded; the endpoint answers 502."""


class LocationNotFound(Exception):
    """No such location row; the endpoint answers 404 `not_found`."""


def storage_root() -> Path:
    """Storage root: `ROUTE_GUIDE_MAPTHUMBS`, else `server/data/mapthumbs`."""
    configured = os.environ.get("ROUTE_GUIDE_MAPTHUMBS")
    root = Path(configured) if configured else DEFAULT_ROOT
    root = root if root.is_absolute() else (HERE / root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def render_or_load(conn, location_id: int, fetch_tile=None) -> bytes:
    """Return the thumbnail JPEG for `location_id`, rendering only when stale.

    `fetch_tile(z, x, y) -> bytes` defaults to `fetch_osm_tile`. Raises
    `LocationNotFound` for an unknown id and `TileFetchFailed` when a tile
    cannot be fetched — in that case nothing is written, so a transient
    outage can never be frozen into the cache.
    """
    row = conn.execute(
        "SELECT id, name, address, lat, lon, coords_source "
        "FROM locations WHERE id=?",
        (location_id,),
    ).fetchone()
    if row is None:
        raise LocationNotFound(str(location_id))

    root = storage_root()
    jpg_path = root / f"{location_id}.jpg"
    meta_path = root / f"{location_id}.jpg.meta"
    token = _render_token(row)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()

    cached = _cache_hit(jpg_path, meta_path, digest)
    if cached is not None:
        return cached

    fetch = fetch_tile or fetch_osm_tile
    data = _render(row, fetch)

    _atomic_write(jpg_path, data)
    _atomic_write(
        meta_path,
        json.dumps(
            {
                "hash": digest,
                "location_id": location_id,
                "lat": row["lat"],
                "lon": row["lon"],
                "coords_source": row["coords_source"],
                "zoom": ZOOM,
                "attribution": ATTRIBUTION,
            },
            indent=2,
        ).encode("utf-8"),
    )
    return data


def fetch_osm_tile(z: int, x: int, y: int) -> bytes:
    """Default fetcher: one tile from tile.openstreetmap.org, on demand."""
    import httpx

    url = TILE_URL.format(z=z, x=x, y=y)
    try:
        response = httpx.get(
            url,
            timeout=FETCH_TIMEOUT,
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "image/png,image/*;q=0.8",
            },
        )
        response.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - every transport failure is a 502
        raise TileFetchFailed(f"{z}/{x}/{y}: {exc}") from exc
    if not response.content:
        raise TileFetchFailed(f"{z}/{x}/{y}: empty body")
    return response.content


# --- cache -----------------------------------------------------------------

def _render_token(row) -> str:
    """Everything the pixels depend on; a change here invalidates the cache."""
    return json.dumps(
        {
            "lat": row["lat"],
            "lon": row["lon"],
            "coords_source": row["coords_source"],
            "name": row["name"],
            "address": row["address"],
            "zoom": ZOOM,
            "layout": "mosaic-2x2-v1",
        },
        sort_keys=True,
    )


def _cache_hit(jpg_path: Path, meta_path: Path, digest: str) -> bytes | None:
    if not jpg_path.is_file() or not meta_path.is_file():
        return None
    try:
        stored = json.loads(meta_path.read_text(encoding="utf-8")).get("hash")
    except (OSError, ValueError):
        return None
    if stored != digest:
        return None
    try:
        return jpg_path.read_bytes()
    except OSError:
        return None


def _atomic_write(path: Path, data: bytes) -> None:
    """Temp file in the same directory + os.replace — never a half-written jpg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --- rendering -------------------------------------------------------------

def _render(row, fetch_tile) -> bytes:
    if row["lat"] is None or row["lon"] is None:
        image = _placeholder_card(row["name"], row["address"])
    else:
        image = _mosaic(row["lat"], row["lon"], fetch_tile)
        if row["coords_source"] == "osm_approx":
            _draw_approx_band(image)
    try:
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=JPEG_QUALITY)
        return buf.getvalue()
    finally:
        image.close()


def lonlat_to_world_px(lat: float, lon: float, zoom: int = ZOOM) -> tuple[float, float]:
    """Standard Web-Mercator slippy-tile math: degrees -> world pixels."""
    world = TILE * (2 ** zoom)
    lat = max(-MAX_LAT, min(MAX_LAT, float(lat)))
    x = (float(lon) + 180.0) / 360.0 * world
    sin_y = math.sin(math.radians(lat))
    sin_y = max(-0.9999, min(0.9999, sin_y))
    y = (0.5 - math.log((1.0 + sin_y) / (1.0 - sin_y)) / (4.0 * math.pi)) * world
    return x, y


def tile_window(lat: float, lon: float, zoom: int = ZOOM) -> tuple[int, int, float, float]:
    """Tile-aligned 2x2 window `(x0, y0, dot_x, dot_y)` containing the point.

    The window snaps to whole tiles because two tiles only cover the full 512
    canvas when the window starts on a tile boundary: an arbitrary offset
    leaves an uncovered strip of background on one edge (visible, and exactly
    what the first smoke render showed). The cost of snapping is that the
    location can sit up to half a tile (~450 m at zoom 15) off-centre, so the
    marker is drawn at the point's real position inside the canvas instead of
    in the middle.
    """
    px, py = lonlat_to_world_px(lat, lon, zoom)
    tiles = 2 ** zoom
    x0 = int(round(px / TILE)) - 1
    y0 = int(round(py / TILE)) - 1
    x0 = min(max(x0, 0), tiles - MOSAIC_TILES)
    y0 = min(max(y0, 0), tiles - MOSAIC_TILES)
    return x0, y0, px - x0 * TILE, py - y0 * TILE


def _mosaic(lat: float, lon: float, fetch_tile) -> Image.Image:
    x0, y0, dot_x, dot_y = tile_window(lat, lon)
    tiles = 2 ** ZOOM
    canvas = Image.new("RGB", (SIZE, SIZE), (40, 40, 40))
    for dy in range(MOSAIC_TILES):
        for dx in range(MOSAIC_TILES):
            tx = (x0 + dx) % tiles
            ty = y0 + dy
            if ty < 0 or ty >= tiles:
                continue
            payload = fetch_tile(ZOOM, tx, ty)
            try:
                with Image.open(io.BytesIO(payload)) as tile:
                    tile = tile.convert("RGB")
            except Exception as exc:  # noqa: BLE001 - a broken tile is a 502
                raise TileFetchFailed(f"undecodable tile {ZOOM}/{tx}/{ty}: {exc}") from exc
            canvas.paste(tile, (dx * TILE, dy * TILE))

    draw = ImageDraw.Draw(canvas, "RGBA")
    _draw_centre_dot(draw, dot_x, dot_y)
    _draw_attribution(draw)
    return canvas


def _draw_centre_dot(draw, x: float, y: float) -> None:
    """A marker at the point's real pixel — the thumbnail always means *this* spot."""
    cx = min(max(int(round(x)), 18), SIZE - 18)
    cy = min(max(int(round(y)), 18), SIZE - 18)
    draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=(255, 255, 255, 235),
                 outline=(20, 20, 20, 255), width=2)


def _draw_attribution(draw) -> None:
    height = 30
    top = SIZE - height
    draw.rectangle((0, top, SIZE, SIZE), fill=(*ATTR_BG, 165))
    font = _font(16)
    draw.text((8, top + 6), ATTRIBUTION, font=font, fill=(255, 255, 255))


def _draw_approx_band(image: Image.Image) -> None:
    """I10: the approximation is visible on every surface this image lands on.

    Pillow's default font has no em dash glyph (it draws the notdef box), so
    the separator in `APPROX_BAND` is drawn as a short rule: the band must be
    *legible*, and a tofu box is exactly the kind of "looks fine in code"
    defect this image is meant to prevent.
    """
    height = 38
    bottom = SIZE - 30
    top = bottom - height
    draw = ImageDraw.Draw(image, "RGBA")
    draw.rectangle((0, top, SIZE, bottom), fill=(*BAND_BG, 240))

    font = _font(22)
    left, right = APPROX_BAND.split("—")
    left, right = left.strip(), right.strip()
    gap, dash_w, dash_h = 10, 20, 4
    text_y = top + 8
    total = (draw.textlength(left, font=font) + gap + dash_w + gap
             + draw.textlength(right, font=font))
    x = (SIZE - total) / 2
    draw.text((x, text_y), left, font=font, fill=BAND_INK)
    dash_x = x + draw.textlength(left, font=font) + gap
    dash_y = text_y + 14
    draw.rectangle((dash_x, dash_y, dash_x + dash_w, dash_y + dash_h), fill=BAND_INK)
    draw.text((dash_x + dash_w + gap, text_y), right, font=font, fill=BAND_INK)


def _placeholder_card(name: str, address: str | None) -> Image.Image:
    """No coords: name + address on gray. Never invents a location."""
    image = Image.new("RGB", (SIZE, SIZE), BG)
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, SIZE - 11, SIZE - 11), outline=(160, 160, 160), width=2)

    title_font = _font(30)
    body_font = _font(21)
    small_font = _font(16)

    y = 96
    for line in _wrap(name or "Unnamed location", title_font, SIZE - 80, draw):
        draw.text((40, y), line, font=title_font, fill=INK)
        y += 38
    y += 10
    if address:
        for line in _wrap(address, body_font, SIZE - 80, draw):
            draw.text((40, y), line, font=body_font, fill=MUTED)
            y += 28
    draw.text((40, SIZE - 56), PLACEHOLDER_NOTE, font=small_font, fill=MUTED)
    return image


def _font(size: int):
    """Pillow >= 10.1 can size the default font; older builds get the bitmap one."""
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - legacy Pillow
        return ImageFont.load_default()


def _wrap(text: str, font, max_width: int, draw) -> list[str]:
    words = str(text).split()
    if not words:
        return []
    lines = [words[0]]
    for word in words[1:]:
        candidate = f"{lines[-1]} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            lines[-1] = candidate
        else:
            lines.append(word)
    return lines
