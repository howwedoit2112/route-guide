#!/usr/bin/env python3
"""Generate the Route Guide PWA icon set (Task 2).

Emits, into `pwa/public/icons/` (NOT served from this directory — this file
lives under `pwa/tools/`, which the static mount never sees):

    icon-192.png            192x192  rounded square, transparent corners
    icon-512.png            512x512  same art at install-prompt size
    icon-maskable-512.png   512x512  full-bleed background, art inside the
                                     maskable safe zone (Android crops it)
    apple-touch-icon-180.png 180x180 full-bleed square (iOS rounds it itself)

Art: a high-contrast amber route line with two waypoints, terminating in a
white map pin, on the app's near-black theme colour. Everything is drawn at 4x
and downsampled with LANCZOS so the edges are clean at every size.

Run with the server venv (Pillow is pinned there):

    cd server && .venv/Scripts/python.exe ../pwa/tools/make_icons.py

The committed PNGs are the artifact; re-run this only to change the artwork.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

BG = (0x1A, 0x1A, 0x1A, 255)      # == manifest theme_color
ROUTE = (0xFF, 0xB0, 0x2E, 255)   # amber route line / waypoints
PIN = (0xFF, 0xFF, 0xFF, 255)     # white pin body
SS = 4                            # supersample factor

# Normalised art coordinates (0..1). The route climbs from the yard (bottom
# left) through two waypoints to the delivery pin (top right).
ROUTE_POINTS = [
    (0.08, 0.88),
    (0.32, 0.68),
    (0.18, 0.46),
    (0.44, 0.34),
    (0.62, 0.40),
]
WAYPOINTS = ROUTE_POINTS[1:-1]
PIN_CENTER = (0.68, 0.19)
PIN_RADIUS = 0.105
PIN_TAIL_DEPTH = 0.20

RESAMPLE = Image.Resampling.LANCZOS  # Pillow 13 (pinned in server/.venv)


def _scaled(points, art_scale: float, canvas: int):
    off = canvas * (1.0 - art_scale) / 2.0
    span = canvas * art_scale
    return [(off + x * span, off + y * span) for x, y in points]


def render(size: int, *, rounded: bool, art_scale: float) -> Image.Image:
    canvas = size * SS
    img = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if rounded:
        draw.rounded_rectangle(
            [0, 0, canvas - 1, canvas - 1], radius=int(canvas * 0.22), fill=BG
        )
    else:
        draw.rectangle([0, 0, canvas - 1, canvas - 1], fill=BG)

    route = _scaled(ROUTE_POINTS, art_scale, canvas)
    draw.line(
        route,
        fill=ROUTE,
        width=max(1, int(canvas * art_scale * 0.075)),
        joint="curve",
    )

    dot_r = canvas * art_scale * 0.032
    for x, y in _scaled(WAYPOINTS, art_scale, canvas):
        draw.ellipse([x - dot_r, y - dot_r, x + dot_r, y + dot_r], fill=ROUTE)

    (px, py), = _scaled([PIN_CENTER], art_scale, canvas)
    pin_r = canvas * art_scale * PIN_RADIUS
    tail = canvas * art_scale * PIN_TAIL_DEPTH
    draw.polygon(
        [(px - pin_r * 0.72, py + pin_r * 0.45),
         (px, py + tail),
         (px + pin_r * 0.72, py + pin_r * 0.45)],
        fill=PIN,
    )
    draw.ellipse([px - pin_r, py - pin_r, px + pin_r, py + pin_r], fill=PIN)
    hole_r = pin_r * 0.40
    draw.ellipse([px - hole_r, py - hole_r, px + hole_r, py + hole_r], fill=BG)

    return img.resize((size, size), RESAMPLE)


ICONS = {
    # name: (size, rounded corners, art scale)
    "icon-192.png": (192, True, 0.86),
    "icon-512.png": (512, True, 0.86),
    "icon-maskable-512.png": (512, False, 0.60),
    "apple-touch-icon-180.png": (180, False, 0.78),
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the Route Guide PWA icon set.")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "public" / "icons",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    for name, (size, rounded, art_scale) in ICONS.items():
        img = render(size, rounded=rounded, art_scale=art_scale)
        if not rounded:
            # iOS composites the Apple icon on its own background; no alpha.
            img = img.convert("RGB")
        img.save(args.out / name, "PNG", optimize=True)
        print(f"{name:26} {size}x{size}  {img.mode}")


if __name__ == "__main__":
    main()
