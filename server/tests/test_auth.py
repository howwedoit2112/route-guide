"""Auth tests (Task 2): register gate, login, sessions, throttle, roles.

The signup code and fixture password are imported from `server/tests/conftest.py`
(the `client` fixture seeds the signup code with `TEST_SIGNUP_CODE`; the
`admin`/`driver` fixtures hash `FIXTURE_PASSWORD`), so the literals cannot drift.
"""

import hashlib
from types import SimpleNamespace

from fastapi import FastAPI

from app import main as app_main
from conftest import FIXTURE_PASSWORD as ADMIN_PW, TEST_SIGNUP_CODE as SIGNUP_CODE

NEW_PW = "brand-new-password"


def _auth(user):
    return {"Authorization": f"Bearer {user['token']}"}


def _register(client, username, password=NEW_PW, display_name=None, code=SIGNUP_CODE, headers=None):
    payload = {
        "username": username,
        "password": password,
        "display_name": display_name if display_name is not None else username.replace("_", " ").title(),
        "signup_code": code,
    }
    return client.post("/api/register", json=payload, headers=headers or {})


def _login(client, username, password):
    return client.post("/api/login", json={"username": username, "password": password})


def test_register_requires_signup_code(client):
    # absent code
    r = client.post(
        "/api/register",
        json={"username": "newdriver", "password": NEW_PW, "display_name": "New Driver"},
    )
    assert r.status_code == 400
    assert r.json()["error"] == "bad_signup_code"

    # wrong code
    r = _register(client, "newdriver", code="not-the-code")
    assert r.status_code == 400
    assert r.json()["error"] == "bad_signup_code"

    # missing required field
    r = client.post("/api/register", json={"username": "newdriver", "signup_code": SIGNUP_CODE})
    assert r.status_code == 400
    assert r.json()["error"] == "missing_fields"

    # nothing was created: the account cannot log in
    assert _login(client, "newdriver", NEW_PW).status_code == 401


def test_register_creates_driver(client, admin):
    r = _register(client, "relief_driver")
    assert r.status_code == 201
    user = r.json()["user"]
    assert user["username"] == "relief_driver"
    assert user["display_name"] == "Relief Driver"
    assert user["role"] == "driver"
    assert set(user) == {"id", "username", "display_name", "role"}

    login = _login(client, "relief_driver", NEW_PW)
    assert login.status_code == 200
    me = client.get("/api/me", headers={"Authorization": f"Bearer {login.json()['token']}"})
    assert me.status_code == 200
    assert me.json()["role"] == "driver"


def test_register_duplicate_username_409(client, admin):
    # users.username is COLLATE NOCASE, so casing must not sneak a duplicate through
    r = _register(client, admin["username"].upper())
    assert r.status_code == 409
    # the existing row is untouched and still logs in with its own password
    assert _login(client, admin["username"], ADMIN_PW).status_code == 200


def test_login_success_returns_token(client, admin, conn):
    r = _login(client, admin["username"], ADMIN_PW)
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["token"], str) and len(body["token"]) >= 32
    assert body["user"]["username"] == admin["username"]
    assert body["user"]["role"] == "admin"

    # only the sha256 digest is persisted: the raw token appears nowhere in sessions
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE token_sha256=?", (body["token"],)
        ).fetchone()[0]
        == 0
    )
    digest = hashlib.sha256(body["token"].encode("utf-8")).hexdigest()
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE token_sha256=?", (digest,)
        ).fetchone()[0]
        == 1
    )

    me = client.get("/api/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200
    assert me.json() == {
        "id": admin["id"],
        "username": admin["username"],
        "display_name": "Admin",
        "role": "admin",
    }


def test_login_wrong_password_401(client, admin):
    assert _login(client, admin["username"], "definitely-not-it").status_code == 401
    # unknown usernames are a plain 401 too, never a hint that the account is missing
    assert _login(client, "nobody-here", "definitely-not-it").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer made-up"}).status_code == 401


def test_login_throttle_after_5_failures(client, admin):
    for _ in range(5):
        assert _login(client, admin["username"], "wrong").status_code == 401
    assert _login(client, admin["username"], "wrong").status_code == 429
    # the throttle is checked before the password, so even the right one is refused
    assert _login(client, admin["username"], ADMIN_PW).status_code == 429


def test_throttle_case_insensitive(client, admin):
    for username in ("admin", "Admin", "ADMIN", "aDMin", "admIN"):
        assert _login(client, username, "wrong").status_code == 401
    # a sixth attempt in yet another casing shares the same bucket
    assert _login(client, admin["username"].upper(), "wrong").status_code == 429


def test_register_throttle_keyed_on_cf_header(client):
    ip_a = {"CF-Connecting-IP": "203.0.113.10"}
    ip_b = {"CF-Connecting-IP": "198.51.100.7"}
    for _ in range(5):
        assert _register(client, "throttle_a", code="wrong-code", headers=ip_a).status_code == 400
    assert _register(client, "throttle_a", code="wrong-code", headers=ip_a).status_code == 429
    # a different client is not punished for IP A's failures
    r = _register(client, "throttle_b", code="wrong-code", headers=ip_b)
    assert r.status_code == 400
    assert r.json()["error"] == "bad_signup_code"


def test_login_clears_prior_failures(client, admin):
    for _ in range(4):
        assert _login(client, admin["username"], "wrong").status_code == 401
    assert _login(client, admin["username"], ADMIN_PW).status_code == 200
    # the success wiped those four, so four more failures must not trip the throttle
    for _ in range(4):
        assert _login(client, admin["username"], "wrong").status_code == 401
    assert _login(client, admin["username"], ADMIN_PW).status_code == 200


def test_logout_revokes_token(client, admin):
    assert client.get("/api/me", headers=_auth(admin)).status_code == 200
    r = client.post("/api/logout", headers=_auth(admin))
    assert r.status_code == 200
    assert client.get("/api/me", headers=_auth(admin)).status_code == 401
    # the session row is gone, so a second logout is not authenticated anymore
    assert client.post("/api/logout", headers=_auth(admin)).status_code == 401


def test_expired_session_rejected(client, admin, conn):
    from datetime import datetime, timedelta, timezone

    def _stamp(moment):
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    now = datetime.now(timezone.utc)

    # tokens are stored as sha256 only, never raw
    raw = conn.execute(
        "SELECT COUNT(*) FROM sessions WHERE token_sha256=?", (admin["token"],)
    ).fetchone()[0]
    assert raw == 0
    digest = hashlib.sha256(admin["token"].encode("utf-8")).hexdigest()
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE token_sha256=?", (digest,)
        ).fetchone()[0]
        == 1
    )

    # a FRESH session is left alone: two /api/me calls must not move the expiry,
    # otherwise the sliding window would renew on every request (unbounded
    # lifetime). Ages here are set explicitly because timestamps store whole
    # seconds — a just-created row refreshed inside the same second would compare
    # equal and prove nothing. One day old is well inside the 15-day guard.
    conn.execute(
        "UPDATE sessions SET created_at=?, expires_at=? WHERE token_sha256=?",
        (_stamp(now - timedelta(days=1)), _stamp(now + timedelta(days=29)), digest),
    )
    conn.commit()
    row = conn.execute(
        "SELECT created_at, expires_at FROM sessions WHERE token_sha256=?", (digest,)
    ).fetchone()
    fresh_created, fresh_expires = row["created_at"], row["expires_at"]
    assert client.get("/api/me", headers=_auth(admin)).status_code == 200
    assert client.get("/api/me", headers=_auth(admin)).status_code == 200
    row = conn.execute(
        "SELECT created_at, expires_at FROM sessions WHERE token_sha256=?", (digest,)
    ).fetchone()
    assert (row["created_at"], row["expires_at"]) == (fresh_created, fresh_expires)

    # a session older than 15 days slides forward to a fresh 30-day window
    conn.execute(
        "UPDATE sessions SET created_at=?, expires_at=? WHERE token_sha256=?",
        (_stamp(now - timedelta(days=20)), _stamp(now + timedelta(days=10)), digest),
    )
    conn.commit()
    assert client.get("/api/me", headers=_auth(admin)).status_code == 200
    refreshed = conn.execute(
        "SELECT expires_at FROM sessions WHERE token_sha256=?", (digest,)
    ).fetchone()["expires_at"]
    assert datetime.strptime(refreshed, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    ) > now + timedelta(days=25)

    # past expiry: rejected, and the dead row is dropped
    conn.execute(
        "UPDATE sessions SET expires_at=? WHERE token_sha256=?",
        ("2020-01-01T00:00:00Z", digest),
    )
    conn.commit()
    assert client.get("/api/me", headers=_auth(admin)).status_code == 401
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE token_sha256=?", (digest,)
        ).fetchone()[0]
        == 0
    )


def test_driver_gets_403_on_admin_endpoint(client, admin):
    assert _register(client, "relief_driver").status_code == 201
    token = _login(client, "relief_driver", NEW_PW).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Task 3 mounts the real admin-only route, so no probe routes are needed:
    # this now exercises require_admin/require_user themselves.
    payload = {"code": "Z-1", "name": "Probe route"}
    assert client.post("/api/routes", json=payload).status_code == 401
    assert client.post("/api/routes", json=payload, headers=headers).status_code == 403
    # ...and the gate admits the role it exists for: an admin token passes, so a
    # "403 for everyone" mutant cannot survive on the driver 403 alone.
    assert client.post("/api/routes", json=payload, headers=_auth(admin)).status_code == 201
    # same path shape behind require_user: the driver is allowed, so the 403 above
    # is the role check, not a broken route
    assert client.get("/api/routes", headers=headers).status_code == 200
    assert client.get("/api/routes").status_code == 401


def test_prune_and_inactive_and_ip_fallbacks(client, admin, conn):
    from app import auth

    # 1. prune-on-login: a long-expired row is dropped by the next successful login
    stale_digest = hashlib.sha256(b"stale-session").hexdigest()
    conn.execute(
        "INSERT INTO sessions(user_id, token_sha256, expires_at, created_at) VALUES (?,?,?,?)",
        (admin["id"], stale_digest, "2020-01-01T00:00:00Z", "2019-12-02T00:00:00Z"),
    )
    conn.commit()
    assert _login(client, admin["username"], ADMIN_PW).status_code == 200
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE token_sha256=?", (stale_digest,)
        ).fetchone()[0]
        == 0
    )

    # 2. a deactivated account loses access, cannot log back in, and its dead
    #    session row is deleted (same as the expired branch)
    created = _register(client, "relief_driver")
    assert created.status_code == 201
    driver_id = created.json()["user"]["id"]
    driver_token = _login(client, "relief_driver", NEW_PW).json()["token"]
    driver_digest = hashlib.sha256(driver_token.encode("utf-8")).hexdigest()

    conn.execute("UPDATE users SET active=0 WHERE id=?", (driver_id,))
    conn.commit()
    driver_headers = {"Authorization": f"Bearer {driver_token}"}
    assert client.get("/api/me", headers=driver_headers).status_code == 401
    assert _login(client, "relief_driver", NEW_PW).status_code == 401
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE token_sha256=?", (driver_digest,)
        ).fetchone()[0]
        == 0
    )

    # 3. client_ip falls through CF -> last X-Forwarded-For hop -> socket peer
    def stub(headers, host="192.0.2.9"):
        return SimpleNamespace(headers=headers, client=SimpleNamespace(host=host))

    assert auth.client_ip(stub({"x-forwarded-for": "1.1.1.1, 2.2.2.2"})) == "2.2.2.2"
    assert auth.client_ip(stub({})) == "192.0.2.9"


def test_health_open(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "mirror": None, "mirror_age_s": None}


def test_module_app_builds():
    assert isinstance(app_main.app, FastAPI)
    paths = {route.path for route in app_main.app.routes}
    assert {"/api/register", "/api/login", "/api/logout", "/api/me", "/api/health"} <= paths


def test_admin_disable_user_endpoint(client, admin, driver, conn):
    """DELETE /api/users/{id} is the v1 'delete': active=0, sessions dropped,
    the token is refused at once and login is refused afterwards."""
    # a driver cannot disable anyone, an admin cannot disable themselves,
    # and an unknown id is a 404
    assert client.delete(f"/api/users/{admin['id']}", headers=_auth(driver)).status_code == 403
    assert client.delete(f"/api/users/{admin['id']}", headers=_auth(admin)).status_code == 400
    assert client.delete("/api/users/999999", headers=_auth(admin)).status_code == 404

    assert client.get("/api/me", headers=_auth(driver)).status_code == 200
    r = client.delete(f"/api/users/{driver['id']}", headers=_auth(admin))
    assert r.status_code == 200
    assert r.json() == {"ok": True, "user_id": driver["id"], "active": 0}

    assert client.get("/api/me", headers=_auth(driver)).status_code == 401
    assert conn.execute("SELECT active FROM users WHERE id=?", (driver["id"],)).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id=?", (driver["id"],)).fetchone()[0] == 0
    assert _login(client, driver["username"], ADMIN_PW).status_code == 401

    again = client.delete(f"/api/users/{driver['id']}", headers=_auth(admin))
    assert again.status_code == 200 and again.json()["active"] == 0
