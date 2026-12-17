"""Fuel Log proxy — /api/fuel/* forwards to the fuel-log API (2026-12-16).

The Route Guide PWA's CSP is `default-src 'self'`, so the Fuel tab cannot call
fuel.trihardgaming.com cross-origin. It calls /api/fuel/* on this server and
the proxy forwards to the fuel-log server on 127.0.0.1:9120. The proxy holds no
credentials of its own: the client's Authorization header is passed through
verbatim, and a request without one is forwarded without one.

`httpx.MockTransport` stands in for the fuel-log server — no sockets, no fuel
DB in these tests.
"""

import json

import httpx
import pytest


def make_client(db_path, handler, upstream="http://fuel.test:9120"):
    from fastapi.testclient import TestClient

    from app.main import create_app

    transport = httpx.MockTransport(handler)
    return TestClient(create_app(db_path, fuel_upstream=upstream, fuel_transport=transport))


@pytest.fixture
def seen():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({
            "method": request.method,
            "url": str(request.url),
            "path": request.url.path,
            "query": request.url.query.decode() if isinstance(request.url.query, bytes) else str(request.url.query),
            "headers": dict(request.headers),
            "body": request.content,
        })
        if request.url.path == "/api/login":
            return httpx.Response(200, json={"token": "fuel-token-1",
                                             "user": {"id": 1, "username": "derek",
                                                      "display_name": "Derek", "role": "admin"}})
        if request.url.path == "/api/sync":
            return httpx.Response(200, json={"me": {"id": 1}, "trucks": [], "users": [], "entries": []})
        if request.url.path == "/api/entries" and request.method == "POST":
            return httpx.Response(201, json={"id": 42, "odometer_reset": False})
        return httpx.Response(200, json={"url": str(request.url), "method": request.method})

    handler.calls = calls
    return handler


def test_login_is_forwarded_with_method_path_and_body(db_path, seen):
    with make_client(db_path, seen) as client:
        resp = client.post("/api/fuel/login", json={"username": "derek", "password": "pw-12345678"})
    assert resp.status_code == 200
    assert resp.json()["token"] == "fuel-token-1"
    assert len(seen.calls) == 1
    call = seen.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "http://fuel.test:9120/api/login"
    assert json.loads(call["body"]) == {"username": "derek", "password": "pw-12345678"}
    assert call["headers"].get("content-type", "").startswith("application/json")
    assert "authorization" not in call["headers"], "an anonymous login request must stay anonymous"


def test_authorization_is_forwarded_verbatim(db_path, seen):
    """A fuel token is a fuel-DB session — route-guide's own auth is not consulted."""
    with make_client(db_path, seen) as client:
        resp = client.get("/api/fuel/sync", headers={"Authorization": "Bearer fuel-token-xyz"})
    assert resp.status_code == 200
    call = seen.calls[0]
    assert call["url"] == "http://fuel.test:9120/api/sync"
    assert call["headers"]["authorization"] == "Bearer fuel-token-xyz"


def test_a_non_route_guide_token_is_still_forwarded(db_path, seen):
    """The proxy never validates the token itself — fuel-log answers 401 for bad ones."""
    def handler(request: httpx.Request) -> httpx.Response:
        seen(request)
        return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "Session expired"}})

    with make_client(db_path, handler) as client:
        resp = client.get("/api/fuel/me", headers={"Authorization": "Bearer not-a-route-session"})
    assert resp.status_code == 401
    assert resp.json() == {"error": {"code": "unauthorized", "message": "Session expired"}}
    assert seen.calls[0]["headers"]["authorization"] == "Bearer not-a-route-session"


def test_query_string_is_forwarded(db_path, seen):
    with make_client(db_path, seen) as client:
        resp = client.get("/api/fuel/reports/summary?from_ms=1&to_ms=2&group=truck")
    assert resp.status_code == 200
    call = seen.calls[0]
    assert call["path"] == "/api/reports/summary"
    assert "from_ms=1" in call["query"] and "to_ms=2" in call["query"] and "group=truck" in call["query"]


def test_post_body_and_201_pass_through_verbatim(db_path, seen):
    with make_client(db_path, seen) as client:
        resp = client.post("/api/fuel/entries",
                           json={"truck_id": 3, "gallons_milli": 62400, "mileage": 184209,
                                 "is_full": True, "client_uuid": "u-1"},
                           headers={"Authorization": "Bearer fuel-token-xyz"})
    assert resp.status_code == 201
    assert resp.json() == {"id": 42, "odometer_reset": False}
    call = seen.calls[-1]
    assert call["url"] == "http://fuel.test:9120/api/entries"
    assert json.loads(call["body"])["client_uuid"] == "u-1"


def test_confirm_required_409_is_passed_through_unchanged(db_path):
    payload = {"error": {"code": "confirm_required",
                         "reasons": ["That is 2,000 miles since the last fill."]}}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json=payload)

    with make_client(db_path, handler) as client:
        resp = client.post("/api/fuel/entries", json={"truck_id": 1, "gallons_milli": 1000, "mileage": 1})
    assert resp.status_code == 409
    assert resp.json() == payload


def test_patch_and_delete_are_forwarded(db_path, seen):
    with make_client(db_path, seen) as client:
        client.patch("/api/fuel/entries/7", json={"note": "fixed"}, headers={"Authorization": "Bearer t"})
        client.delete("/api/fuel/entries/7", headers={"Authorization": "Bearer t"})
    assert [c["method"] for c in seen.calls] == ["PATCH", "DELETE"]
    assert seen.calls[0]["url"] == "http://fuel.test:9120/api/entries/7"
    assert seen.calls[1]["url"] == "http://fuel.test:9120/api/entries/7"


def test_csv_export_keeps_its_content_type_and_disposition(db_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"date,time,truck\n",
                              headers={"content-type": "text/csv; charset=utf-8",
                                       "content-disposition": "attachment; filename=fuel-log.csv"})

    with make_client(db_path, handler) as client:
        resp = client.get("/api/fuel/reports/export.csv?from_ms=1&to_ms=2")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert resp.headers["content-disposition"] == "attachment; filename=fuel-log.csv"
    assert resp.content == b"date,time,truck\n"


def test_upstream_unreachable_is_a_502_envelope_not_a_500(db_path):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with make_client(db_path, handler) as client:
        resp = client.get("/api/fuel/health")
    assert resp.status_code == 502
    body = resp.json()
    assert body["error"]["code"] == "fuel_api_unreachable"
    assert body["error"]["message"]


def test_path_traversal_is_refused_without_calling_upstream(db_path, seen):
    with make_client(db_path, seen) as client:
        resp = client.get("/api/fuel/a/..%2F..%2Fusers", headers={"Authorization": "Bearer t"})
    assert resp.status_code == 404
    assert seen.calls == [], "a traversal path must never reach the fuel API"


def test_proxy_responses_stay_exempt_from_the_static_csp(db_path, seen):
    """Same /api semantics as the rest of the JSON API: no CSP header."""
    with make_client(db_path, seen) as client:
        resp = client.get("/api/fuel/health")
    assert resp.status_code == 200
    assert "content-security-policy" not in resp.headers
