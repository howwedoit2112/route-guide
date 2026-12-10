#!/usr/bin/env python
"""Import `seed/stops.csv` through a running Route Guide API (never the DB).

Usage, from the repo root:

    python scripts/import_seed.py --csv seed/stops.csv \\
        --base-url http://127.0.0.1:9125 [--dry-run]

Token handling: `ROUTE_GUIDE_TOKEN` in the environment (a value typed with
`export VAR=$(...)` still hits shell history — prefer the pipe) or
`--token-stdin`, which reads one line from stdin:

    python -m app.manage print-session derek | \\
        python scripts/import_seed.py --csv seed/stops.csv \\
            --base-url http://127.0.0.1:9125 --token-stdin

`--token` exists for convenience and is warned about: the value lands in shell
history. The token is never printed by this script or by the importer.

Run `--dry-run` first: it prints, per row, the planned action plus the composed
notes, maps_link and coords_source, and writes nothing.
"""

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))

from app import importer  # noqa: E402


def _token(args) -> str:
    env_token = os.environ.get("ROUTE_GUIDE_TOKEN", "").strip()
    if args.token_stdin:
        if env_token:
            print(
                "note: --token-stdin given with ROUTE_GUIDE_TOKEN set; "
                "the stdin token wins",
                file=sys.stderr,
            )
        if sys.stdin.isatty():
            print("paste the token, then Enter:", file=sys.stderr)
        token = sys.stdin.readline().strip()
        if token:
            return token
        if env_token:
            print(
                "note: stdin was empty; falling back to ROUTE_GUIDE_TOKEN",
                file=sys.stderr,
            )
            return env_token
        sys.exit("no token on stdin, and ROUTE_GUIDE_TOKEN is not set")

    token = env_token
    if token:
        return token

    if args.token:
        print(
            "warning: --token lands in shell history; prefer --token-stdin",
            file=sys.stderr,
        )
        return args.token.strip()

    sys.exit("no token: set ROUTE_GUIDE_TOKEN, or pipe one with --token-stdin")


def _print_plan(planned: dict) -> None:
    rows = planned["rows"]
    print(f"route {planned['route_code']}: "
          f"{'create' if planned['create_route'] else 'exists (200)'}")
    for index, row in enumerate(rows, 1):
        print(f"[{index}] {row['kind'] or '?':<8} {row['name']}  (seq {row['seq']})")
        print(f"     action        {row['action']}")
        if row["reason"]:
            print(f"     reason        {row['reason']}")
        print(f"     notes         {row['notes']}")
        print(f"     maps_link     {row['maps_link']}")
        print(f"     coords_source {row['coords_source']}")
    creates_locations = sum(1 for row in rows if row["create_location"])
    creates_stops = sum(1 for row in rows if row["create_stop"])
    print(
        f"planned: {'create route + ' if planned['create_route'] else ''}"
        f"{creates_locations} locations, {creates_stops} stops, "
        f"{len(planned['skipped'])} skipped"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="import_seed.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--csv", default="seed/stops.csv", help="seed CSV path")
    parser.add_argument(
        "--base-url", default="http://127.0.0.1:9125", help="API root"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="print the per-row plan and write nothing",
    )
    parser.add_argument(
        "--token-stdin", action="store_true",
        help="read the bearer token from stdin (preferred)",
    )
    parser.add_argument(
        "--token", default=None,
        help="bearer token on the command line (warned: shell history)",
    )
    args = parser.parse_args(argv)

    token = _token(args)
    csv_path = Path(args.csv)
    if not csv_path.exists():
        sys.exit(f"no such CSV: {csv_path}")

    if args.dry_run:
        planned = importer.plan(args.base_url, token, str(csv_path))
        _print_plan(planned)
        return 0

    result = importer.run(args.base_url, token, str(csv_path), dry_run=False)
    print(
        f"created route: {result['created_route']}; "
        f"locations: {result['created_locations']}; "
        f"stops: {result['created_stops']}; "
        f"skipped: {len(result['skipped'])}"
    )
    for skip in result["skipped"]:
        print(f"  skipped {skip['kind']} {skip['name']!r}: {skip['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
