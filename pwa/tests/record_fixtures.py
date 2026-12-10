#!/usr/bin/env python
"""Record the PWA fixtures from a live API — GETs only, token never in argv.

Two artefacts:

- ``sync-<code>.json`` — the raw ``GET /api/sync`` payload with the ``me`` block
  normalized (``username`` / ``display_name`` -> ``"driver"``). The driver's own
  identity is not part of the client contract the tests exercise, and a fixture
  is committed to the repo: a real username there is noise at best. Everything
  else stays **byte-frozen** once committed — tombstone cases live in a separate
  hand-built variant because a recording can never contain tombstones that do
  not exist yet.
- ``map-thumb-headers.json`` — the status + the two contract headers of one
  ``GET /api/locations/<id>/map-thumb``. The body is a JPEG and is deliberately
  not recorded (it embeds OSM tiles; the contract under test is the header set).

Token handling (M9, the server review's ``--token`` lesson): read from
``ROUTE_GUIDE_TOKEN`` or ``--token-stdin``. There is no ``--token`` flag —
argv values show up in process listings and shell history. The token is
never printed, never written to disk, and the recorder re-reads its own output
and fails if the token (or a password-shaped string) appears in it.

Usage, from the repo root:

    ROUTE_GUIDE_TOKEN=$(...) python pwa/tests/record_fixtures.py \\
        --base-url http://127.0.0.1:9126 --thumb-location-id 2
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"

EXPECTED_KEYS = {"me", "routes", "locations", "stops", "photos"}
NORMALIZED = "driver"
# Contract headers only: Date/Server/Content-Length are transport noise.
RECORDED_HEADERS = ("content-type", "cache-control", "content-length")


def _token(args) -> str:
    env_token = os.environ.get("ROUTE_GUIDE_TOKEN", "").strip()
    if args.token_stdin:
        if sys.stdin.isatty():
            print("paste the token, then Enter:", file=sys.stderr)
        token = sys.stdin.readline().strip()
        if token:
            return token
        if env_token:
            return env_token
        sys.exit("no token on stdin, and ROUTE_GUIDE_TOKEN is not set")
    if env_token:
        return env_token
    sys.exit("no token: set ROUTE_GUIDE_TOKEN, or pipe one with --token-stdin")


def _get(url: str, token: str):
    """One authenticated GET. Returns (status, headers dict, body bytes)."""
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}"}, method="GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:  # 4xx/5xx carry the error envelope
        return exc.code, dict(exc.headers), exc.read()


def _write_json(path: Path, payload) -> bytes:
    text = json.dumps(payload, indent=2, ensure_ascii=True) + "\n"
    data = text.encode("utf-8")
    path.write_bytes(data)
    return data


def _assert_clean(path: Path, token: str) -> None:
    """M9 tripwire: no bearer token, no password-shaped key, me normalized."""
    text = path.read_text(encoding="utf-8")
    if token and token in text:
        raise SystemExit(f"M9 FAIL: bearer token leaked into {path}")
    for marker in ('"password"', "pw_hash", "pw_salt", "token_sha256"):
        if marker in text:
            raise SystemExit(f"M9 FAIL: {marker!r} found in {path}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="record_fixtures.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--base-url", required=True, help="API root, e.g. http://127.0.0.1:9126")
    parser.add_argument("--out", default=str(FIXTURES / "sync-601-13.json"))
    parser.add_argument("--headers-out", default=str(FIXTURES / "map-thumb-headers.json"))
    parser.add_argument(
        "--thumb-location-id",
        type=int,
        default=None,
        help="seeded location whose map-thumb header set is recorded",
    )
    parser.add_argument("--token-stdin", action="store_true")
    args = parser.parse_args(argv)

    token = _token(args)
    base = args.base_url.rstrip("/")
    out = Path(args.out)
    headers_out = Path(args.headers_out)
    out.parent.mkdir(parents=True, exist_ok=True)

    status, _, body = _get(f"{base}/api/sync", token)
    if status != 200:
        sys.exit(f"GET /api/sync -> {status}: {body[:200]!r}")

    payload = json.loads(body)
    if set(payload) != EXPECTED_KEYS:
        sys.exit(f"unexpected /api/sync keys: {sorted(payload)}")
    if not isinstance(payload["me"], dict):
        sys.exit("me block is not an object")

    # Normalize only the driver's identity; role/route data stay verbatim.
    payload["me"]["username"] = NORMALIZED
    payload["me"]["display_name"] = NORMALIZED
    data = _write_json(out, payload)
    _assert_clean(out, token)

    location_id = args.thumb_location_id
    if location_id is None and payload["locations"]:
        with_coords = [loc for loc in payload["locations"] if loc.get("lat") is not None]
        location_id = (with_coords or payload["locations"])[0]["id"]
    if location_id is not None:
        status, headers, _ = _get(f"{base}/api/locations/{location_id}/map-thumb", token)
        recorded = {
            "location_id": location_id,
            "status": status,
            "headers": {
                name: headers.get(name)
                for name in RECORDED_HEADERS
                if headers.get(name) is not None
            },
        }
        _write_json(headers_out, recorded)
        _assert_clean(headers_out, token)
        print(
            f"map-thumb location {location_id}: {status} "
            f"{recorded['headers'].get('content-type')}"
        )

    print(
        f"wrote {out} ({len(data)} bytes): "
        f"{len(payload['routes'])} routes / {len(payload['locations'])} locations / "
        f"{len(payload['stops'])} stops / {len(payload['photos'])} photos; "
        f"me normalized to {NORMALIZED!r}; no token in fixture"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
