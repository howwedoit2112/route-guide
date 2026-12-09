"""Authentication primitives: scrypt hashing, bearer sessions, throttle, client IP.

Parameters are the plan's Global Constraints: scrypt N=2^15 r=8 p=1, 16-byte
salt, 32-byte key, n/r/p stored per user row so they can be raised later;
opaque `secrets.token_urlsafe(32)` tokens stored as sha256 only with a 30-day
sliding expiry (refreshed once the session is older than 15 days); login
throttle keyed on the same normalized subject as the `users.username` unique
index (`strip().lower()`), register throttle keyed on the client IP.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
KEY_BYTES = 32
SCRYPT_MAXMEM = 64 * 1024 * 1024

SESSION_DAYS = 30
SESSION_REFRESH_DAYS = 15

THROTTLE_WINDOW_MINUTES = 15
THROTTLE_MAX_FAILURES = 5

LOGIN = "login"
REGISTER = "register"


# --- time helpers ---------------------------------------------------------

def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utcnow_iso() -> str:
    """Timestamp string in the format every row stores (`YYYY-MM-DDTHH:MM:SSZ`)."""
    return _iso(utcnow())


def _as_dt(value) -> datetime:
    """Accept a datetime, an ISO string (with `Z` or `+00:00`), or None (= now)."""
    if value is None:
        return utcnow()
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).astimezone(timezone.utc)


# --- passwords ------------------------------------------------------------

def hash_password(password: str) -> tuple[bytes, bytes, int, int, int]:
    """Return `(hash, salt, n, r, p)` for a new password."""
    salt = secrets.token_bytes(SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=KEY_BYTES,
        maxmem=SCRYPT_MAXMEM,
    )
    return derived, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P


def verify_password(password: str, user_row) -> bool:
    """Constant-time check of `password` against a `users` row."""
    if user_row is None:
        return False
    try:
        salt = user_row["pw_salt"]
        expected = user_row["pw_hash"]
        n = user_row["pw_n"]
        r = user_row["pw_r"]
        p = user_row["pw_p"]
    except (IndexError, KeyError):
        return False
    if not salt or not expected or not n or not r or not p:
        return False
    try:
        derived = hashlib.scrypt(
            str(password).encode("utf-8"),
            salt=bytes(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(bytes(expected)),
            maxmem=max(SCRYPT_MAXMEM, 256 * int(n) * int(r) * int(p)),
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(derived, bytes(expected))


# --- sessions -------------------------------------------------------------

def token_digest(token: str) -> str:
    """sha256 of a raw bearer token — the only form stored in `sessions`."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(conn, user_id: int) -> str:
    """Create a session row and return the raw token (never stored as-is).

    Commits internally: `get_conn` hands every request its own connection, so a
    caller that forgot to commit would lose the session when that connection
    closes (`manage.print_session` relies on this too).
    """
    token = secrets.token_urlsafe(32)
    now = utcnow()
    conn.execute(
        "INSERT INTO sessions(user_id, token_sha256, expires_at, created_at) VALUES (?,?,?,?)",
        (
            int(user_id),
            token_digest(token),
            _iso(now + timedelta(days=SESSION_DAYS)),
            _iso(now),
        ),
    )
    conn.commit()
    return token


_SESSION_SELECT = (
    "SELECT s.id AS session_id, s.expires_at, s.created_at AS session_created_at, "
    "       u.id AS id, u.username, u.display_name, u.role, u.active "
    "FROM sessions s JOIN users u ON u.id = s.user_id "
    "WHERE s.token_sha256 = ?"
)


def current_user(conn, token: str | None, now=None):
    """Resolve a bearer token to its user row, refreshing the sliding expiry.

    Returns the joined user/session row, or None when the token is unknown,
    expired, or the account is inactive. A session older than 15 days is
    refreshed to a fresh 30-day window (both `created_at` and `expires_at`
    move, so the refresh happens once per 15-day window, not on every call).
    """
    if not token:
        return None
    digest = token_digest(token)
    row = conn.execute(_SESSION_SELECT, (digest,)).fetchone()
    if row is None:
        return None

    moment = _as_dt(now)
    try:
        expires = _as_dt(row["expires_at"])
        created = _as_dt(row["session_created_at"])
    except ValueError:
        expires, created = None, None
    if expires is None or created is None or expires <= moment:
        conn.execute("DELETE FROM sessions WHERE id=?", (row["session_id"],))
        conn.commit()
        return None
    if not row["active"]:
        # Mirror the expired branch: a deactivated account's session is dead, so
        # drop the row instead of leaving it for the next opportunistic prune.
        conn.execute("DELETE FROM sessions WHERE id=?", (row["session_id"],))
        conn.commit()
        return None

    if moment - created > timedelta(days=SESSION_REFRESH_DAYS):
        conn.execute(
            "UPDATE sessions SET created_at=?, expires_at=? WHERE id=?",
            (
                _iso(moment),
                _iso(moment + timedelta(days=SESSION_DAYS)),
                row["session_id"],
            ),
        )
        conn.commit()
        row = conn.execute(_SESSION_SELECT, (digest,)).fetchone()
    return row


def prune_expired_sessions(conn, now=None) -> None:
    """Drop sessions that ran out — called opportunistically on login/register."""
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_iso(_as_dt(now)),))
    conn.commit()


# --- client IP ------------------------------------------------------------

def client_ip(request) -> str:
    """Cloudflare's header, else the last X-Forwarded-For hop, else the socket peer.

    Trustworthy only because the server binds loopback and uvicorn runs with
    `--forwarded-allow-ips 127.0.0.1` (Global Constraints).
    """
    cf = request.headers.get("cf-connecting-ip")
    if cf and cf.strip():
        return cf.strip()
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            return hops[-1]
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    return host or ""


# --- throttle -------------------------------------------------------------

def _cutoff(now=None) -> str:
    return _iso(_as_dt(now) - timedelta(minutes=THROTTLE_WINDOW_MINUTES))


def failure_count(conn, subject: str, kind: str, now=None) -> int:
    """Failures for `subject` inside the window, pruning older rows first."""
    conn.execute(
        "DELETE FROM login_attempts WHERE subject=? AND kind=? AND ts < ?",
        (subject, kind, _cutoff(now)),
    )
    conn.commit()
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM login_attempts WHERE subject=? AND kind=?",
        (subject, kind),
    ).fetchone()
    return int(row["n"])


def is_throttled(conn, subject: str, kind: str, now=None) -> bool:
    return failure_count(conn, subject, kind, now) >= THROTTLE_MAX_FAILURES


def record_failure(conn, subject: str, kind: str, now=None) -> None:
    conn.execute(
        "INSERT INTO login_attempts(subject, kind, ts) VALUES (?,?,?)",
        (subject, kind, _iso(_as_dt(now))),
    )
    conn.commit()


def clear_failures(conn, subject: str, kind: str) -> None:
    """Successful login wipes the subject's bucket — four old failures plus one
    typo must not lock a legitimate user out (Global Constraints)."""
    conn.execute(
        "DELETE FROM login_attempts WHERE subject=? AND kind=?", (subject, kind)
    )
    conn.commit()
