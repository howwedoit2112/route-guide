"""Seed CSV importer — HTTP API only, never a direct database write.

`seed/stops.csv` is the in-repo canonical copy. The importer plans every row
from one `GET /api/routes/<code>/full` snapshot, then creates the missing
route/locations/stops through the admin API, so the same code path runs against
a live server and against the app's `TestClient`.

Locked rules (plan Task 6, authoritative):

- Empty CSV field -> **NULL** for `address`, `lat`, `lon`, `maps_link`,
  `notes`, `approach`. `lat`/`lon` are **never** fabricated as `0.0`; a
  non-numeric non-empty coordinate sends the row to `skipped` with a reason
  instead of being guessed.
- `stop.seq` is taken from the CSV for **every** row (the seed has two seq=0
  rows — yard and delivery); the kind CASE + `id` tiebreaker in
  `logic.STOP_ORDER_SQL` is what orders them.
- `notes` are composed as ``"[county: <county>] " + <csv notes>`` with empty
  parts omitted; `approach` is a column, never a notes prefix.
- Idempotency: `GET /full` 404 -> create route + all locations + stops;
  200 -> skip any stop whose `(kind, location name)` is already present and any
  location whose `(name, address)` appears in the payload (address casefolded +
  whitespace-collapsed; an empty address dedupes on name only).

This module never prints the bearer token and never echoes it in an error.
"""

import csv
import math
from contextlib import contextmanager

import httpx

# Every one of the twelve CSV columns is mapped; nothing is dropped.
REQUIRED_COLUMNS = (
    "seq",
    "route",
    "kind",
    "name",
    "address",
    "lat",
    "lon",
    "maps_link",
    "county",
    "approach",
    "notes",
    "coords_source",
)

# stop kind -> location kind. The yard/plant sharing rule lives in main.py.
LOCATION_KIND = {"yard": "yard", "pickup": "farm", "delivery": "plant"}


@contextmanager
def client_for(base_url: str):
    """The HTTP client the importer posts through.

    A seam on purpose: tests substitute a context manager yielding the app's
    `TestClient`, so the suite exercises the real endpoints without a socket.
    """
    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        yield client


# --- normalization (locked) ----------------------------------------------


def _clean(value):
    """CSV cell -> stripped string, or None when empty (empty becomes NULL)."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _coord(raw, field):
    """`(value, reason)` for a coordinate: empty -> (None, None), never 0.0.

    Non-finite cells (`nan`, `inf`, `-inf`) are treated like any other invalid
    coordinate: the row is skipped with a reason, so a NaN can never reach a
    REAL column and poison `route_full`'s JSON for the PWA.
    """
    text = _clean(raw)
    if text is None:
        return None, None
    try:
        value = float(text)
    except ValueError:
        return None, f"invalid {field} {text!r}"
    if not math.isfinite(value):
        return None, f"invalid {field} {text!r} (not finite)"
    return value, None


def compose_notes(county, notes):
    """`[county: X] <notes>` with empty parts omitted; None when both empty."""
    parts = []
    county = _clean(county)
    notes = _clean(notes)
    if county:
        parts.append(f"[county: {county}]")
    if notes:
        parts.append(notes)
    return " ".join(parts) or None


def _norm(text):
    """casefold + whitespace-collapse — the resolver's name normalization."""
    return " ".join(str(text).casefold().split())


# --- CSV + HTTP -----------------------------------------------------------


def _read_csv(csv_path):
    with open(csv_path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [name for name in REQUIRED_COLUMNS if name not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{csv_path}: missing columns {missing}")
        return [dict(row) for row in reader]


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _fetch_full(client, token, code):
    """The route snapshot, or None when the route does not exist yet (404)."""
    resp = client.get(f"/api/routes/{code}/full", headers=_auth(token))
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise RuntimeError(
            f"GET /api/routes/{code}/full failed: {resp.status_code} {resp.text}"
        )
    return resp.json()


def _expect(resp, status, what):
    if resp.status_code != status:
        raise RuntimeError(f"{what} failed: {resp.status_code} {resp.text}")
    return resp.json()


# --- planning -------------------------------------------------------------


def _plan_row(row, by_name, by_name_addr, seen_stops):
    """One plan entry: what this CSV row would do, plus what it would store."""
    kind = _clean(row["kind"])
    name = _clean(row["name"])
    entry = {
        "seq": None,
        "kind": kind,
        "name": name,
        "location_kind": LOCATION_KIND.get(kind),
        "address": _clean(row["address"]),
        "lat": None,
        "lon": None,
        "maps_link": _clean(row["maps_link"]),
        "coords_source": _clean(row["coords_source"]),
        "approach": _clean(row["approach"]),
        "notes": compose_notes(row["county"], row["notes"]),
        "location_id": None,
        "location_entry": None,
        "create_location": False,
        "create_stop": False,
        "action": "",
        "reason": None,
    }

    try:
        entry["seq"] = int(_clean(row["seq"]))
    except (TypeError, ValueError):
        entry["action"] = "skip row"
        entry["reason"] = f"invalid seq {row['seq']!r}"
        return entry

    if kind not in LOCATION_KIND or not name:
        entry["action"] = "skip row"
        entry["reason"] = f"unknown kind/name ({kind!r}, {name!r})"
        return entry

    lat, lat_reason = _coord(row["lat"], "lat")
    lon, lon_reason = _coord(row["lon"], "lon")
    if lat_reason or lon_reason:
        entry["action"] = "skip row"
        entry["reason"] = lat_reason or lon_reason
        return entry
    entry["lat"], entry["lon"] = lat, lon

    name_key = _norm(name)
    stop_key = (kind, name_key)
    if stop_key in seen_stops:
        entry["action"] = "skip row"
        entry["reason"] = "stop already present"
        return entry

    # Index values are either {"id": <existing location id>} or the plan entry
    # that will create the location earlier in this run.
    addr_key = None if entry["address"] is None else _norm(entry["address"])
    if addr_key is None:
        owner = by_name.get(name_key)  # empty address: dedupe on name only
    else:
        owner = by_name_addr.get((name_key, addr_key))

    if owner is not None and "id" in owner:
        entry["location_id"] = owner["id"]
        entry["create_stop"] = True
        entry["action"] = f"existing location #{owner['id']}; create stop (seq {entry['seq']})"
    elif owner is not None:
        entry["location_entry"] = owner
        entry["create_stop"] = True
        entry["action"] = f"reuse location from {owner['name']!r}; create stop (seq {entry['seq']})"
    else:
        entry["create_location"] = True
        entry["create_stop"] = True
        entry["action"] = f"create location + stop (seq {entry['seq']})"
        by_name.setdefault(name_key, entry)
        if addr_key is not None:
            by_name_addr[(name_key, addr_key)] = entry

    seen_stops.add(stop_key)
    return entry


def _plan(base_url, token, csv_path):
    """Build the full plan without writing anything."""
    rows = _read_csv(csv_path)
    if not rows:
        raise ValueError(f"{csv_path}: no data rows")

    code = _clean(rows[0]["route"])
    if not code:
        raise ValueError(f"{csv_path}: empty route code")
    mixed = sorted({_clean(row["route"]) for row in rows} - {code}, key=str)
    if mixed:
        raise ValueError(f"{csv_path}: more than one route ({code!r}, {mixed!r})")

    with client_for(base_url) as client:
        full = _fetch_full(client, token, code)

    by_name = {}
    by_name_addr = {}
    seen_stops = set()
    if full is not None:
        for location in full["locations"]:
            owner = {"id": location["id"]}
            by_name.setdefault(_norm(location["name"]), owner)
            by_name_addr[
                (_norm(location["name"]), _norm(location["address"] or ""))
            ] = owner
        for stop in full["stops"]:
            seen_stops.add((stop["kind"], _norm(stop["location"]["name"])))

    entries = [
        _plan_row(row, by_name, by_name_addr, seen_stops) for row in rows
    ]
    skipped = [
        {
            "seq": entry["seq"],
            "kind": entry["kind"],
            "name": entry["name"],
            "reason": entry["reason"],
        }
        for entry in entries
        if not entry["create_stop"]
    ]
    return {
        "route_code": code,
        "create_route": full is None,
        "full": full,
        "rows": entries,
        "skipped": skipped,
    }


def plan(base_url: str, token: str, csv_path: str) -> dict:
    """Read-only plan for `--dry-run`: per-row actions with what would be stored."""
    result = _plan(base_url, token, csv_path)
    result.pop("full")
    return result


# --- execution ------------------------------------------------------------


def run(base_url: str, token: str, csv_path: str, dry_run: bool = False) -> dict:
    """Import `csv_path` through the API. Returns counts plus skipped rows."""
    planned = _plan(base_url, token, csv_path)
    code = planned["route_code"]
    result = {
        "created_locations": 0,
        "created_stops": 0,
        "created_route": False,
        "skipped": planned["skipped"],
    }
    if dry_run:
        return result

    with client_for(base_url) as client:
        route_id = None if planned["full"] is None else planned["full"]["route"]["id"]
        if route_id is None:
            body = {"code": code, "name": code}
            route = _expect(
                client.post("/api/routes", json=body, headers=_auth(token)),
                201,
                "POST /api/routes",
            )
            route_id = route["route"]["id"]
            result["created_route"] = True

        for entry in planned["rows"]:
            if not entry["create_stop"]:
                continue
            location_id = entry["location_id"]
            if entry["create_location"]:
                body = {
                    "kind": entry["location_kind"],
                    "name": entry["name"],
                    "address": entry["address"],
                    "lat": entry["lat"],
                    "lon": entry["lon"],
                    "maps_link": entry["maps_link"],
                    "coords_source": entry["coords_source"],
                }
                location = _expect(
                    client.post("/api/locations", json=body, headers=_auth(token)),
                    201,
                    f"POST /api/locations ({entry['name']})",
                )
                location_id = location["location"]["id"]
                entry["location_id"] = location_id
                result["created_locations"] += 1
            elif location_id is None:
                location_id = entry["location_entry"]["location_id"]

            body = {
                "route_id": route_id,
                "seq": entry["seq"],
                "kind": entry["kind"],
                "location_id": location_id,
                "approach": entry["approach"],
                "notes": entry["notes"],
            }
            _expect(
                client.post("/api/stops", json=body, headers=_auth(token)),
                201,
                f"POST /api/stops ({entry['name']})",
            )
            result["created_stops"] += 1

    return result
