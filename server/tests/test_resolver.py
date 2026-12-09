"""Task 4 tests: Google Maps link resolver + SSRF guard (plan-review Critical C1).

Every test injects a fake fetch — this suite never opens a socket. The four
recorded URLs live in `fixtures_recorded_urls.py` (live resolutions 2026-12-09),
and the tests compare against each fixture's own `expect` block: the fixture is
the contract, so a fixture edit the parser disagrees with fails a test instead
of sitting there as dead data.

The guard is the point of the task: `POST /api/resolve-link` sits behind a
public Cloudflare tunnel, so an unguarded fetch would be a LAN port scanner.
`check_url_allowed` gates the URL, `_httpx_fetch` re-checks every redirect hop,
and the effective URL is re-checked after the walk; the tests below pin the
allowlist boundary (substring hosts, label shape), the hop re-validation (302 to
the NAS), the hop cap (six 302s abort), the effective-URL re-check and the
"never raise" contract.

"Never fetched" is asserted with a RECORDING fetch, never a raising one:
`resolve_maps_link` swallows fetch exceptions into `fetch_failed`, so a bomb
that raises passes whether or not the guard fired. Recording calls can fail.
"""

from functools import partial

import fixtures_recorded_urls as recorded

from app import geo


def _hdr(user):
    return {"Authorization": f"Bearer {user['token']}"}


class _ScriptedFetch:
    """A fetch returning one scripted `(url, status)`, recording its calls."""

    def __init__(self, value):
        self.value = value
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class _RecordingFetch:
    """A benign fetch that records calls and never raises.

    Returning a valid allowed (url, status) rather than raising is what makes
    "was this URL fetched?" falsifiable — see the module docstring.
    """

    def __init__(self, value=("https://www.google.com/", 200)):
        self.value = value
        self.calls = []

    def __call__(self, url, timeout):
        self.calls.append(url)
        return self.value


def _assert_fixture(result, expect):
    """Assert a resolver result against a fixture's own `expect` block."""
    assert set(result) == {"kind", "lat", "lon", "address", "place_name", "reason"}
    for key in ("kind", "lat", "lon", "address", "place_name"):
        assert result[key] == expect[key], (key, result, expect)


# --- the four recorded resolutions -----------------------------------------


def test_pin_parses_coords():
    case = recorded.PIN_POWERLINE
    fetch = _ScriptedFetch((case["url"], 200))

    result = geo.resolve_maps_link("https://maps.app.goo.gl/powerline", fetch)

    assert fetch.calls == ["https://maps.app.goo.gl/powerline"]
    _assert_fixture(result, case["expect"])
    # 6+ decimals survive: a rounded-to-3-decimals pin can land on the wrong
    # side of a farm lane, so the parser must not reformat the number.
    assert repr(result["lat"]) == "41.473762"
    assert result["reason"] is None


def test_place_parses_address():
    case = recorded.PLACE_NORBERT

    result = geo.resolve_maps_link("https://maps.app.goo.gl/norbert", _ScriptedFetch((case["url"], 200)))

    # "7081 1b Rd" is an address, not a name — the ^\d rule, not wishful split.
    _assert_fixture(result, case["expect"])


def test_place_splits_name_and_address():
    case = recorded.PLACE_NAME_SHULER

    result = geo.resolve_maps_link("https://maps.app.goo.gl/shuler", _ScriptedFetch((case["url"], 200)))

    _assert_fixture(result, case["expect"])


def test_plant_name_with_dash():
    case = recorded.PLACE_NAME_DASH_GREENVILLE

    result = geo.resolve_maps_link("https://maps.app.goo.gl/greenville", _ScriptedFetch((case["url"], 200)))

    # The dash inside "Foremost Farms USA - Greenville Dairy Campus" survives.
    _assert_fixture(result, case["expect"])


# --- dir / non-numeric q ---------------------------------------------------


def test_dir_link_takes_destination():
    """The destination pair wins; the trailing @viewport is never the answer."""
    url = (
        "https://www.google.com/maps/dir/Nor-Bert+Yard/41.327100,-86.321500/"
        "@41.600000,-85.900000,15z/data=!4m2!4m1!3e0"
    )

    result = geo.resolve_maps_link(url, _ScriptedFetch((url, 200)))

    assert result["kind"] == "pin"
    assert (result["lat"], result["lon"]) == (41.3271, -86.3215)
    assert (result["lat"], result["lon"]) != (41.6, -85.9)


def test_ll_q_requires_numeric_pairs():
    """`q=Shuler+Dairy+Farms,+Baroda` is a search, not a pin — never fabricate."""
    for url in (
        "https://www.google.com/maps?q=Shuler+Dairy+Farms,+Baroda",
        "https://www.google.com/maps?ll=Shuler+Dairy+Farms,+Baroda",
    ):
        result = geo.resolve_maps_link(url, _ScriptedFetch((url, 200)))

        assert result["kind"] != "pin", url
        assert result["lat"] is None and result["lon"] is None, url
        assert result["reason"], url


# --- failures never raise --------------------------------------------------


def test_network_error_returns_error():
    fetch = _ScriptedFetch(RuntimeError("connection reset by peer"))

    result = geo.resolve_maps_link("https://maps.app.goo.gl/offline", fetch)

    assert result["kind"] == "error"
    assert result["reason"]
    assert result["lat"] is None and result["lon"] is None
    assert set(result) == {"kind", "lat", "lon", "address", "place_name", "reason"}


def test_consent_page_returns_error():
    """An expired share 200s the consent interstitial; that is not a location."""
    consent = (
        "https://consent.google.com/m?continue=https%3A%2F%2Fwww.google.com%2Fmaps"
        "%3Fq%3D41.473762%2C-85.909933&gl=US"
    )

    result = geo.resolve_maps_link("https://maps.app.goo.gl/expired", _ScriptedFetch((consent, 200)))

    assert result["kind"] == "error"
    # consent.google.com is INSIDE the allowlist (it ends with '.google.com'),
    # so this one is refused by the parser, not the guard; the effective-URL
    # re-check is pinned separately in test_substring_host_rejected.
    assert result["reason"]
    # Even though the embedded continue= carries a coordinate pair, nothing is
    # invented from it — the effective page is a consent screen.
    assert result["lat"] is None and result["lon"] is None


# --- SSRF guard ------------------------------------------------------------


def test_localhost_url_rejected(client, admin, monkeypatch):
    bad = "http://127.0.0.1:9125/api/sync"
    assert geo.check_url_allowed(bad) is not None

    bomb = _RecordingFetch()
    monkeypatch.setattr(geo, "_httpx_fetch", bomb)

    result = geo.resolve_maps_link(bad)
    assert result["kind"] == "error"
    assert result["reason"]
    assert bomb.calls == [], "a rejected URL must never be fetched"

    # And through the real endpoint: always 200, failure carried as kind=error.
    resp = client.post("/api/resolve-link", json={"url": bad}, headers=_hdr(admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "error"
    assert body["reason"]
    assert set(body) == {"kind", "lat", "lon", "address", "place_name", "reason"}
    assert bomb.calls == [], "the endpoint must not fetch a rejected URL either"


def test_resolve_link_admin_only(client, admin, driver):
    """Admin-only, per the plan's field-level authority table."""
    payload = {"url": "http://127.0.0.1:9125/api/sync"}

    resp = client.post("/api/resolve-link", json=payload, headers=_hdr(driver))
    assert resp.status_code == 403, resp.text

    # Same body, admin: the endpoint is open, the resolver still refuses it.
    resp = client.post("/api/resolve-link", json=payload, headers=_hdr(admin))
    assert resp.status_code == 200, resp.text


def test_non_object_body_is_200_missing_url(client, admin):
    """A JSON list/string body is a request-shape oddity, not a 422.

    The endpoint's contract is "always 200; failures carry kind:error" (plan
    Task 4), so the body is typed `Any` and normalised with `isinstance(...,
    dict)`. Full FastAPI 422/500 envelope unification is deferred to the PWA
    plan; this test pins the body-shape arm only.
    """
    for payload in (["https://goo.gl/abc"], "https://goo.gl/abc"):
        resp = client.post("/api/resolve-link", json=payload, headers=_hdr(admin))

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["kind"] == "error"
        assert body["reason"] == "missing_url"


class _FakeResponse:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}


class _FakeClient:
    """Minimal httpx.Client stand-in: scripted responses, records every GET."""

    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def get(self, url):
        self.requested.append(url)
        if url not in self.routes:
            raise AssertionError(f"unexpected fetch of {url}")
        return self.routes[url]


def test_redirect_to_lan_host_rejected():
    """An allowed-looking short link 302s to the NAS — the hop is re-checked."""
    short = "https://maps.app.goo.gl/lan"
    lan = "http://192.168.50.28:5432/"
    fake = _FakeClient({short: _FakeResponse(302, {"Location": lan})})
    fetch = partial(geo._httpx_fetch, client=fake)

    result = geo.resolve_maps_link(short, fetch)

    assert result["kind"] == "error"
    assert result["reason"]
    assert fake.requested == [short], "the LAN hop must be rejected before it is sent"


def test_too_many_redirects_aborts():
    """MAX_HOPS is load-bearing: six allowed-host 302s abort, never loop.

    Hop semantics (plan: "max 5 hops"): 4 and 5 redirects are followed; the
    sixth allowed-host 302 exhausts the budget and aborts. Without the cap a
    self-referential chain would fetch forever on a public endpoint.
    """
    chain = [f"https://www.google.com/maps?h={n}" for n in range(7)]
    routes = {url: _FakeResponse(302, {"Location": chain[n + 1]}) for n, url in enumerate(chain[:-1])}
    fake = _FakeClient(routes)

    result = geo.resolve_maps_link(chain[0], partial(geo._httpx_fetch, client=fake))

    assert result["kind"] == "error"
    assert result["reason"] == "too_many_redirects"
    assert len(fake.requested) == 6, fake.requested
    assert fake.requested == chain[:6], "the 7th hop must never be requested"

    # The budget is not tighter than specified: five redirects are FOLLOWED and
    # the destination is parsed (six requests, the last one a 200).
    followed = [f"https://www.google.com/maps?h={n}" for n in range(5)]
    followed.append("https://www.google.com/maps?q=41.5,-85.9")
    routes = {url: _FakeResponse(302, {"Location": followed[n + 1]}) for n, url in enumerate(followed[:-1])}
    routes[followed[-1]] = _FakeResponse(200)
    fake = _FakeClient(routes)

    result = geo.resolve_maps_link(followed[0], partial(geo._httpx_fetch, client=fake))

    assert result["kind"] == "pin", result
    assert (result["lat"], result["lon"]) == (41.5, -85.9)
    assert fake.requested == followed, fake.requested


def test_substring_host_rejected():
    # The guard matches labels, never substrings: '.goo.gl' inside
    # 'goo.gl.evil.tld' and 'google.com' inside 'evil-google.com' are not hosts.
    for bad in ("https://maps.app.goo.gl.evil.tld/", "https://evil-google.com/"):
        assert geo.check_url_allowed(bad) is not None, bad

        bomb = _RecordingFetch()
        result = geo.resolve_maps_link(bad, bomb)
        assert result["kind"] == "error", bad
        assert result["reason"], bad
        assert bomb.calls == [], f"a rejected URL must never be fetched: {bad}"

    # Legit hosts still pass: bare domains and real subdomains.
    for good in (
        "https://maps.app.goo.gl/abc",
        "https://goo.gl/abc",
        "https://google.com/maps?q=1,2",
        "https://www.google.com/maps?q=1,2",
        "https://maps.google.com/maps?q=1,2",
    ):
        assert geo.check_url_allowed(good) is None, good

    # Label shape: ONE trailing dot is the same DNS name ('google.com.'), but a
    # leading dot or an empty internal label is not a host at all.
    assert geo.check_url_allowed("https://google.com./maps?q=1,2") is None
    assert geo.check_url_allowed("https://WWW.GOOGLE.COM./maps?q=1,2") is None
    assert geo.check_url_allowed("https://..google.com/maps?q=1,2") is not None
    assert geo.check_url_allowed("https://.google.com/maps?q=1,2") is not None
    assert geo.check_url_allowed("https://google..com/maps?q=1,2") is not None

    # Same guard: userinfo and non-80/443 ports are refused outright.
    assert geo.check_url_allowed("https://user:pw@www.google.com/maps?q=1,2") is not None
    assert geo.check_url_allowed("https://www.google.com:8443/maps?q=1,2") is not None
    assert geo.check_url_allowed("ftp://www.google.com/maps") is not None

    # The EFFECTIVE URL is re-checked after the fetch: an allowed short link
    # that lands on an escaping host is refused before parsing, even though the
    # /maps/place/ slug there would parse into a perfectly good place.
    fetch = _ScriptedFetch(("https://maps.app.goo.gl.evil.tld/maps/place/X", 200))
    result = geo.resolve_maps_link("https://maps.app.goo.gl/abc", fetch)
    assert result["kind"] == "error"
    assert result["reason"] == "host_not_allowed"
    assert fetch.calls == ["https://maps.app.goo.gl/abc"]
