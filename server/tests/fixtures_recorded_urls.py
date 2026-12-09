"""Verbatim recorded Google Maps resolutions from 2026-12-09.

These are the *final* URLs the resolver saw live on 2026-12-09 (g_ep/skid
tracking blobs trimmed — the parser must ignore them; structural parts
verbatim). They are the contract for `app.geo.resolve_maps_link`: if a future
Google change breaks one of these, the fixture expectation is what moves, not
the parser — unless the plan itself says otherwise.

Expected results were locked by the plan (Task 4) from those same resolutions:

  * Powerline Jr.  -> pin, coords 41.473762 / -85.909933
  * Nor-Bert       -> place, address-only ("7081 1b Rd" starts with a digit)
  * Shuler         -> place with place_name "Shuler Dairy Farms"
  * Greenville     -> place with a dash inside the name (must survive parsing)
"""

PIN_POWERLINE = {
    "name": "pin (Powerline Jr.)",
    "url": "https://www.google.com/maps?q=41.473762,-85.909933&entry=gps&shorturl=1",
    "expect": {
        "kind": "pin",
        "lat": 41.473762,
        "lon": -85.909933,
        "place_name": None,
        "address": None,
    },
}

PLACE_NORBERT = {
    "name": "place, address-only (Nor-Bert)",
    "url": (
        "https://www.google.com/maps/place/7081+1b+Rd,+Bremen,+IN+46506/"
        "data=!4m2!3m1!1s0x8816b38c9fd6398d:0x22d0f4f8b1b9306c!18m1!1e1"
    ),
    "expect": {
        "kind": "place",
        "lat": None,
        "lon": None,
        "place_name": None,
        "address": "7081 1b Rd, Bremen, IN 46506",
    },
}

PLACE_NAME_SHULER = {
    "name": "place with name (Shuler Dairy Farms)",
    "url": (
        "https://www.google.com/maps/place/Shuler+Dairy+Farms,+10823+Date+Rd,+Baroda,+MI+49101/"
        "data=!4m2!3m1!1s0x8810dec1c01007dd:0x58baede5280e0325!18m1!1e1"
    ),
    "expect": {
        "kind": "place",
        "lat": None,
        "lon": None,
        "place_name": "Shuler Dairy Farms",
        "address": "10823 Date Rd, Baroda, MI 49101",
    },
}

PLACE_NAME_DASH_GREENVILLE = {
    "name": "place with dash in the name (Greenville plant)",
    "url": (
        "https://www.google.com/maps/place/"
        "Foremost+Farms+USA+-+Greenville+Dairy+Campus,+Greenville,+MI+48838/"
        "data=!4m2!3m1!1s0x88188d03e70cac33:0x6dce53fb085576b!18m1!1e1"
    ),
    "expect": {
        "kind": "place",
        "lat": None,
        "lon": None,
        "place_name": "Foremost Farms USA - Greenville Dairy Campus",
        "address": "Greenville, MI 48838",
    },
}

CASES = (
    PIN_POWERLINE,
    PLACE_NORBERT,
    PLACE_NAME_SHULER,
    PLACE_NAME_DASH_GREENVILLE,
)
