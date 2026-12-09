"""Auth tests (Task 2): register gate, login, sessions, throttle, roles.

Constants here must match `server/tests/conftest.py`: the `client` fixture seeds
the signup code with `SIGNUP_CODE` and the `admin`/`driver` fixtures hash
`ADMIN_PW`.
"""

import hashlib

from fastapi import Depends, FastAPI

from app import main as app_main
from app.main import require_admin, require_user

SIGNUP_CODE = "task2-signup-code"
ADMIN_PW = "fixture-password-123"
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


def test_login_success_returns_token(client, admin):
    r = _login(client, admin["username"], ADMIN_PW)
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["token"], str) and len(body["token"]) >= 32
    assert body["user"]["username"] == admin["username"]
    assert body["user"]["role"] == "admin"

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

    # a session older than 15 days slides forward to a fresh 30-day window
    now = datetime.now(timezone.utc)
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


def test_driver_gets_403_on_admin_endpoint(client):
    assert _register(client, "relief_driver").status_code == 201
    token = _login(client, "relief_driver", NEW_PW).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Task 2 ships no admin-only routes yet, so mount probes on the live app to
    # prove require_user/require_admin themselves (Task 3 reuses them as-is).
    client.app.router.add_api_route(
        "/api/routes", lambda: {"ok": True}, methods=["POST"], dependencies=[Depends(require_admin)]
    )
    client.app.router.add_api_route(
        "/api/probe", lambda: {"ok": True}, methods=["POST"], dependencies=[Depends(require_user)]
    )

    assert client.post("/api/routes").status_code == 401
    assert client.post("/api/routes", headers=headers).status_code == 403
    # same path shape behind require_user: the driver is allowed, so the 403 above
    # is the role check, not a broken route
    assert client.post("/api/probe", headers=headers).status_code == 200
    assert client.post("/api/probe").status_code == 401


def test_health_open(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "mirror": None, "mirror_age_s": None}


def test_module_app_builds():
    assert isinstance(app_main.app, FastAPI)
    paths = {route.path for route in app_main.app.routes}
    assert {"/api/register", "/api/login", "/api/logout", "/api/me", "/api/health"} <= paths
