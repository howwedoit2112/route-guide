"""Google Maps link resolution for the Route Guide server (Task 4).

The endpoint that calls this sits behind a public Cloudflare tunnel, so the
fetch is a security boundary, not a convenience: an unguarded "fetch whatever
the driver pasted, following redirects" is a LAN port scanner wearing a
driver's badge. Two rules carry the whole guard (plan-review Critical C1):

  1. `check_url_allowed` — http/https only, no userinfo, port 80/443/None, and
     the hostname must EQUAL or END WITH `"." + <allowlisted domain>`. Label
     boundary, never a substring: `evil-google.com` and
     `maps.app.goo.gl.evil.tld` both fail.
  2. `_httpx_fetch` walks redirects MANUALLY (`follow_redirects=False`) and
     re-runs rule 1 before every hop, because an allowlisted short-link host
     can 302 to `http://192.168.50.28:5432/`.

`resolve_maps_link` never raises: every failure is `{"kind": "error", ...}` so
an unresolvable link degrades to "type the address by hand", never a 500.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote_plus, urljoin, urlsplit

ALLOWED_HOSTS = (
    "maps.app.goo.gl",
    "goo.gl",
    "google.com",
    "maps.google.com",
    "www.google.com",
)

ALLOWED_SCHEMES = ("http", "https")
ALLOWED_PORTS = (None, 80, 443)

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_HOPS = 5
FETCH_TIMEOUT = 15.0
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

PLACE_MARKER = "/maps/place/"
DIR_MARKER = "/maps/dir/"

# A coordinate pair inside a path segment: 41.327100,-86.321500
_COORD_PAIR = re.compile(r"(-?\d{1,3}(?:\.\d+)?),(-?\d{1,3}(?:\.\d+)?)")
_ADDRESS_START = re.compile(r"^\d")

RESULT_KEYS = ("kind", "lat", "lon", "address", "place_name", "reason")


class BlockedURL(Exception):
    """A URL (or a redirect hop) failed the allowlist; carries the reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _result(kind: str, *, lat=None, lon=None, address=None, place_name=None, reason=None) -> dict:
    return {
        "kind": kind,
        "lat": lat,
        "lon": lon,
        "address": address,
        "place_name": place_name,
        "reason": reason,
    }


def error_result(reason: str) -> dict:
    """The single error shape: every failure path, internal or caller-facing.

    `resolve_maps_link` returns it, and callers that reject before fetching
    (`POST /api/resolve-link` with a missing `url`) reuse it so there is one
    spelling of the locked dict.
    """
    return _result("error", reason=reason)


# --- the guard ------------------------------------------------------------


def check_url_allowed(url: str) -> str | None:
    """None when `url` may be fetched, else a short reject reason."""
    if not isinstance(url, str) or not url.strip():
        return "empty_url"
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return "unparseable_url"

    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        return "scheme_not_allowed"
    # http://user:pass@google.com@evil.tld style games — refuse userinfo outright.
    if parts.username is not None or parts.password is not None:
        return "userinfo_not_allowed"
    try:
        port = parts.port
    except ValueError:
        return "invalid_port"
    if port not in ALLOWED_PORTS:
        return "port_not_allowed"

    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return "missing_host"
    # A single trailing dot is the same DNS name ('google.com.'), but a leading
    # dot or an empty internal label ('..google.com', 'google..com') is not a
    # host at all — refuse it rather than let endswith() match its suffix.
    if host.startswith(".") or ".." in host:
        return "host_not_allowed"
    for allowed in ALLOWED_HOSTS:
        # Label boundary: 'goo.gl' matches 'goo.gl' and 'maps.goo.gl' but never
        # 'goo.gl.evil.tld'; 'google.com' never matches 'evil-google.com'.
        if host == allowed or host.endswith("." + allowed):
            return None
    return "host_not_allowed"


# --- fetch (manual redirect walk) ----------------------------------------


def _location_header(response):
    headers = getattr(response, "headers", None) or {}
    return headers.get("location") or headers.get("Location")


def _walk(get, url: str) -> tuple[str, int]:
    """Follow redirects by hand, re-checking the allowlist before every hop."""
    current = url
    for _ in range(MAX_HOPS + 1):
        reason = check_url_allowed(current)
        if reason is not None:
            # Aborts before the request is sent: the LAN hop is never opened.
            raise BlockedURL(reason)
        response = get(current)
        status = getattr(response, "status_code", 0)
        location = _location_header(response)
        if status in REDIRECT_STATUSES and location:
            # Relative Location values are resolved against the URL that
            # produced them, then re-validated on the next loop pass.
            current = urljoin(current, str(location))
            continue
        return current, status
    raise BlockedURL("too_many_redirects")


def _httpx_fetch(url: str, timeout: float = FETCH_TIMEOUT, client=None) -> tuple[str, int]:
    """Default fetch: (final_url, status_code), redirects walked manually.

    `client` exists so tests can drive the walk with a scripted fake — the
    redirect guard then runs exactly as it does in production, no network.
    """
    import httpx

    owned = client is None
    if owned:
        client = httpx.Client(
            follow_redirects=False,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
        )
    try:
        return _walk(client.get, url)
    finally:
        if owned:
            client.close()


# --- parsing --------------------------------------------------------------


def _numeric_pair(text: str) -> tuple[float, float] | None:
    """'41.473762,-85.909933' -> floats; anything else -> None (no guessing)."""
    bits = [bit.strip() for bit in str(text).split(",")]
    if len(bits) != 2:
        return None
    try:
        lat, lon = float(bits[0]), float(bits[1])
    except (TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def _parse_pin(parts):
    """`q=` / `ll=` pins: BOTH values must parse as floats."""
    query = parse_qs(parts.query, keep_blank_values=False)
    for key in ("q", "ll"):
        for raw in query.get(key, ()):
            pair = _numeric_pair(raw)
            if pair is not None:
                return pair
    return None


def _parse_place(path: str):
    index = path.find(PLACE_MARKER)
    if index == -1:
        return None
    slug = path[index + len(PLACE_MARKER):]
    for separator in ("/", "?", "#"):
        cut = slug.find(separator)
        if cut != -1:
            slug = slug[:cut]
    text = unquote_plus(slug).strip()
    segments = [segment.strip() for segment in text.split(",") if segment.strip()]
    if not segments:
        return None
    first = segments[0]
    if _ADDRESS_START.match(first):
        # '7081 1b Rd' is an address; a street number is never a place name.
        return {"place_name": None, "address": ", ".join(segments)}
    remainder = ", ".join(segments[1:])
    return {"place_name": first, "address": remainder or None}


def _parse_dir(path: str):
    """Destination coords: last pair between /dir/ and /data=, minus the viewport."""
    index = path.find(DIR_MARKER)
    if index == -1:
        return None
    segment = path[index + len(DIR_MARKER):]
    cut = segment.find("/data=")
    if cut != -1:
        segment = segment[:cut]
    # '/dir/A/B/@41.6,-85.9,15z' — the @-component is the viewport, never the
    # destination, wherever Google puts it relative to /data=.
    components = [part for part in segment.split("/") if not part.startswith("@")]
    pairs = _COORD_PAIR.findall("/".join(components))
    if not pairs:
        return None
    lat, lon = pairs[-1]
    return float(lat), float(lon)


def _parse(final_url: str):
    try:
        parts = urlsplit(final_url)
    except ValueError:
        return None
    path = parts.path or ""

    pin = _parse_pin(parts)
    if pin is not None:
        return _result("pin", lat=pin[0], lon=pin[1])

    place = _parse_place(path)
    if place is not None:
        return _result("place", address=place["address"], place_name=place["place_name"])

    destination = _parse_dir(path)
    if destination is not None:
        # The only coord-bearing kind in the locked enum is 'pin'; a dir
        # destination resolves to a pin-drop equivalent.
        return _result("pin", lat=destination[0], lon=destination[1])

    return None


# --- public entry point ---------------------------------------------------


def resolve_maps_link(url: str, fetch=None) -> dict:
    """Resolve a Google Maps share link to {kind, lat, lon, address, place_name, reason}.

    `fetch(final_target, timeout) -> (final_url, status_code)` is injectable;
    the default is `_httpx_fetch`. Never raises.
    """
    fetch = fetch or _httpx_fetch

    reason = check_url_allowed(url)
    if reason is not None:
        return error_result(reason)

    try:
        final_url, status = fetch(url, FETCH_TIMEOUT)
    except BlockedURL as exc:
        return error_result(exc.reason)
    except Exception:
        return error_result("fetch_failed")

    try:
        status = int(status)
    except (TypeError, ValueError):
        return error_result("bad_response")

    if status != 200:
        return error_result(f"http_{status}")

    # Defence in depth for injected fetches: the effective URL gets the same
    # treatment as every hop of the real walk.
    reason = check_url_allowed(final_url)
    if reason is not None:
        return error_result(reason)

    try:
        parsed = _parse(final_url)
    except Exception:
        return error_result("parse_failed")
    if parsed is None:
        return error_result("unrecognized_url")
    return parsed
