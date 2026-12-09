"""Domain logic for routes: audit trail, the route full payload, the sync snapshot.

Pure functions over a `sqlite3.Connection` (the plan's one rule: every logic
function takes `conn` first). The JSON shapes here are the client contract —
field names are locked by the plan, do not improvise.
"""

from app import auth

# Kind-driven order, not seq-driven: the seed has two seq=0 rows (yard and
# delivery), so the kind CASE plus `id ASC` is what makes the payload stable.
STOP_ORDER_SQL = (
    "ORDER BY CASE s.kind WHEN 'yard' THEN 0 WHEN 'delivery' THEN 2 ELSE 1 END, "
    "         s.seq ASC, s.id ASC"
)

LOCATION_FIELDS = (
    "id, kind, name, address, lat, lon, maps_link, coords_source, "
    "created_at, updated_at"
)

STOP_FIELDS = (
    "id, route_id, seq, kind, location_id, approach, directions_text, notes, "
    "updated_at, deleted"
)

PHOTO_FIELDS = "id, stop_id, uploaded_by, path, thumb_path, caption, client_uuid, created_at, deleted"


def _text(value):
    """Audit values are TEXT columns; None stays NULL, everything else stringifies."""
    return None if value is None else str(value)


def audit(conn, table_name, row_id, field, old, new, actor):
    """Insert one audit row. The caller commits (one transaction per request)."""
    conn.execute(
        "INSERT INTO audit_log(table_name, row_id, field, old_value, new_value, "
        "                       actor, ts) VALUES (?,?,?,?,?,?,?)",
        (
            table_name,
            int(row_id),
            field,
            _text(old),
            _text(new),
            actor,
            auth.utcnow_iso(),
        ),
    )


def location_payload(row) -> dict:
    return {name: row[name] for name in LOCATION_FIELDS.split(", ")}


def route_full(conn, code: str) -> dict | None:
    """The route with its locations and ordered stops, or None for an unknown code.

    Stops are ordered yard -> pickups (seq, id) -> delivery; soft-deleted stops
    and photos are excluded. A location appears here only when a live stop on
    this route references it.
    """
    route_row = conn.execute(
        "SELECT id, code, name FROM routes WHERE code=?", (code,)
    ).fetchone()
    if route_row is None:
        return None

    location_rows = conn.execute(
        "SELECT DISTINCT l.id, l.kind, l.name, l.address, l.lat, l.lon, "
        "       l.maps_link, l.coords_source, l.created_at, l.updated_at "
        "FROM locations l JOIN stops s ON s.location_id = l.id "
        "WHERE s.route_id = ? AND s.deleted = 0 "
        "ORDER BY l.id",
        (route_row["id"],),
    ).fetchall()

    stop_rows = conn.execute(
        "SELECT s.id, s.seq, s.kind, s.location_id, s.approach, "
        "       s.directions_text, s.notes, s.updated_at, l.id AS l_id, "
        "       l.kind AS l_kind, l.name AS l_name, l.address AS l_address, "
        "       l.lat AS l_lat, l.lon AS l_lon, l.maps_link AS l_maps_link, "
        "       l.coords_source AS l_coords_source, "
        "       l.created_at AS l_created_at, l.updated_at AS l_updated_at "
        "FROM stops s JOIN locations l ON l.id = s.location_id "
        "WHERE s.route_id = ? AND s.deleted = 0 " + STOP_ORDER_SQL,
        (route_row["id"],),
    ).fetchall()

    stops = []
    for row in stop_rows:
        photo_rows = conn.execute(
            "SELECT id, caption, client_uuid, thumb_path, created_at "
            "FROM photos WHERE stop_id = ? AND deleted = 0 ORDER BY id",
            (row["id"],),
        ).fetchall()
        entry = {
            "id": row["id"],
            "seq": row["seq"],
            "kind": row["kind"],
            "location_id": row["location_id"],
            "approach": row["approach"],
            "directions_text": row["directions_text"],
            "notes": row["notes"],
            "updated_at": row["updated_at"],
        }
        # Same element shape as `route_full.locations`, carried per stop.
        entry["location"] = {
            "id": row["l_id"],
            "kind": row["l_kind"],
            "name": row["l_name"],
            "address": row["l_address"],
            "lat": row["l_lat"],
            "lon": row["l_lon"],
            "maps_link": row["l_maps_link"],
            "coords_source": row["l_coords_source"],
            "created_at": row["l_created_at"],
            "updated_at": row["l_updated_at"],
        }
        entry["photos"] = [
            {
                "id": photo["id"],
                "caption": photo["caption"],
                "client_uuid": photo["client_uuid"],
                "thumb_path": photo["thumb_path"],
                "created_at": photo["created_at"],
            }
            for photo in photo_rows
        ]
        stops.append(entry)

    return {
        "route": {
            "id": route_row["id"],
            "code": route_row["code"],
            "name": route_row["name"],
        },
        "locations": [location_payload(row) for row in location_rows],
        "stops": stops,
    }


def sync_payload(conn, user_row) -> dict:
    """Full snapshot including tombstones (deleted stops/photos keep `deleted: 1`).

    A merge-only client cannot otherwise learn about deletes: omitting deleted
    rows plus "never delete-then-reinsert" leaves stale rows on the device
    forever. `me` is re-read from `users` so the role is the current one, not
    whatever the request's session row said.
    """
    me_row = conn.execute(
        "SELECT id, username, display_name, role FROM users WHERE id=?",
        (user_row["id"],),
    ).fetchone()
    if me_row is None:  # pragma: no cover - a live session implies a live user
        me_row = user_row

    route_rows = conn.execute(
        "SELECT id, code, name, created_at FROM routes ORDER BY id"
    ).fetchall()
    location_rows = conn.execute(
        f"SELECT {LOCATION_FIELDS} FROM locations ORDER BY id"
    ).fetchall()
    stop_rows = conn.execute(
        f"SELECT {STOP_FIELDS} FROM stops ORDER BY id"
    ).fetchall()
    photo_rows = conn.execute(
        f"SELECT {PHOTO_FIELDS} FROM photos ORDER BY id"
    ).fetchall()

    return {
        "me": {
            "id": me_row["id"],
            "username": me_row["username"],
            "display_name": me_row["display_name"],
            "role": me_row["role"],
        },
        "routes": [
            {
                "id": row["id"],
                "code": row["code"],
                "name": row["name"],
                "created_at": row["created_at"],
            }
            for row in route_rows
        ],
        "locations": [location_payload(row) for row in location_rows],
        "stops": [
            {
                "id": row["id"],
                "route_id": row["route_id"],
                "seq": row["seq"],
                "kind": row["kind"],
                "location_id": row["location_id"],
                "approach": row["approach"],
                "directions_text": row["directions_text"],
                "notes": row["notes"],
                "updated_at": row["updated_at"],
                "deleted": row["deleted"],
            }
            for row in stop_rows
        ],
        "photos": [
            {
                "id": row["id"],
                "stop_id": row["stop_id"],
                "uploaded_by": row["uploaded_by"],
                "thumb_path": row["thumb_path"],
                "caption": row["caption"],
                "client_uuid": row["client_uuid"],
                "created_at": row["created_at"],
                "deleted": row["deleted"],
            }
            for row in photo_rows
        ],
    }
