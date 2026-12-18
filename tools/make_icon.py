"""Draws the app icon and saves it as ui/icon.ico (every size Windows uses, in one file).

    .venv\\Scripts\\python.exe tools\\make_icon.py [--preview preview.png]

The icon: a white speech bubble with a sound wave in it (the meeting being heard) and an amber spark
(Claude's suggestions) on an indigo tile in the app's accent colour. The app window shows it in its title
bar and on the taskbar (served as /favicon.ico); the Desktop shortcut uses the same file.
16, 20, 24 and 32 px are drawn on their own pixel grids so they stay sharp; bigger sizes share one drawing.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ICO_PATH = ROOT / "ui" / "icon.ico"
# Exactly 8 sizes: Edge reads only the 8 biggest pictures of an .ico, and the window's title bar needs it to see
# the sharp 16 px one. Windows shrinks the next bigger picture for sizes in between (30, 36, 40...).
SIZES = [16, 20, 24, 32, 48, 64, 128, 256]

TILE = ((112, 102, 245), (62, 50, 190))  # top-left, bottom-right; the app's accent #5146d8 sits in between
SPARK = ((255, 214, 92), (247, 166, 35))  # top, bottom
BUBBLE = (255, 255, 255, 255)

# One drawing per grid, in pixels of that grid. tile/bubble: (left, top, right, bottom, corner radius);
# tail: triangle joined to the bubble; bars: holes in the bubble (the tile shows through); spark: (x, y, radius).
DESIGNS = {
    16: dict(tile=(0, 0, 16, 16, 3.5), bubble=(1, 5, 12, 13, 2.5), tail=[(2, 11), (1.5, 15), (5.5, 12.5)],
             bars=[(4, 8, 5, 10), (6, 6, 7, 12), (8, 7, 9, 11)], spark=(12.5, 3.5, 2.5)),
    20: dict(tile=(0, 0, 20, 20, 4.5), bubble=(2, 6, 14, 16, 3), tail=[(3, 13), (2.5, 18.5), (7, 15)],
             bars=[(4, 10, 6, 12), (7, 8, 9, 14), (10, 9, 12, 13)], spark=(15.5, 4.5, 3.5)),
    24: dict(tile=(0, 0, 24, 24, 5.5), bubble=(2, 7, 17, 18, 4), tail=[(3.5, 15), (2.5, 21.5), (8.5, 17)],
             bars=[(4, 11, 6, 14), (8, 9, 10, 16), (12, 10, 14, 15)], spark=(18.5, 5.5, 4.5)),
    32: dict(tile=(0, 0, 32, 32, 7), bubble=(4, 10, 23, 24, 5.5), tail=[(6.5, 21), (4.5, 28.5), (13, 23)],
             bars=[(6, 15, 9, 19), (12, 12, 15, 22), (18, 14, 21, 20)], spark=(24.5, 7.5, 5.5)),
    256: dict(tile=(0, 0, 256, 256, 56), bubble=(32, 76, 184, 192, 44), tail=[(52, 168), (36, 226), (104, 186)],
              bars=[(51, 116, 69, 152), (83, 94, 101, 174), (115, 106, 133, 162), (147, 120, 165, 148)],
              spark=(196, 62, 44)),
}


def star(cx: float, cy: float, r: float, p: float = 0.62, steps: int = 360) -> list[tuple[float, float]]:
    """A four-pointed spark with curved sides (a superellipse with p < 1)."""
    points = []
    for i in range(steps):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        points.append((cx + r * math.copysign(abs(c) ** (2 / p), c), cy + r * math.copysign(abs(s) ** (2 / p), s)))
    return points


def gradient(size: int, colors, box, diagonal: bool) -> Image.Image:
    x0, y0, x1, y1 = box
    ys, xs = np.mgrid[0:size, 0:size].astype(np.float32)
    t = ((xs - x0) + (ys - y0)) / ((x1 - x0) + (y1 - y0)) if diagonal else (ys - y0) / (y1 - y0)
    t = np.clip(t, 0, 1)[..., None]
    rgb = np.array(colors[0], np.float32) * (1 - t) + np.array(colors[1], np.float32) * t
    return Image.fromarray(rgb.round().astype(np.uint8), "RGB")


def render(size: int) -> Image.Image:
    grid = min(g for g in DESIGNS if g >= size)  # its own drawing, else the next bigger one
    d = DESIGNS[grid]
    k = math.ceil(1024 / size)  # draw big, then shrink by a whole factor: smooth, exact edges
    canvas = size * k
    scale = canvas / grid

    def box(x0, y0, x1, y1):
        return round(x0 * scale), round(y0 * scale), round(x1 * scale) - 1, round(y1 * scale) - 1

    def scaled(points):
        return [(x * scale, y * scale) for x, y in points]

    tile_mask = Image.new("L", (canvas, canvas), 0)
    ImageDraw.Draw(tile_mask).rounded_rectangle(box(*d["tile"][:4]), radius=round(d["tile"][4] * scale), fill=255)

    bubble_mask = Image.new("L", (canvas, canvas), 0)
    draw = ImageDraw.Draw(bubble_mask)
    draw.rounded_rectangle(box(*d["bubble"][:4]), radius=round(d["bubble"][4] * scale), fill=255)
    draw.polygon(scaled(d["tail"]), fill=255)
    for x0, y0, x1, y1 in d["bars"]:
        draw.rounded_rectangle(box(x0, y0, x1, y1), radius=round((x1 - x0) * scale / 2), fill=0)

    cx, cy, r = d["spark"]
    spark_mask = Image.new("L", (canvas, canvas), 0)
    ImageDraw.Draw(spark_mask).polygon(scaled(star(cx, cy, r)), fill=255)

    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    tile_box = [v * scale for v in d["tile"][:4]]
    image.paste(gradient(canvas, TILE, tile_box, diagonal=True), (0, 0), tile_mask)
    image.paste(BUBBLE, (0, 0, canvas, canvas), bubble_mask)
    spark_box = [(cx - r) * scale, (cy - r) * scale, (cx + r) * scale, (cy + r) * scale]
    image.paste(gradient(canvas, SPARK, spark_box, diagonal=False), (0, 0), spark_mask)
    return image.resize((size, size), Image.Resampling.BOX)


def preview(images: dict[int, Image.Image], path: Path) -> None:
    """Every size on a light and a dark background, plus the small ones enlarged to see the pixels."""
    shown, pad = [16, 20, 24, 32, 48, 64, 128, 256], 16
    zooms = [(16, 12), (20, 10), (24, 8), (32, 6), (48, 4)]
    width = max(sum(shown) + pad * (len(shown) + 1), sum(s * z for s, z in zooms) + pad * (len(zooms) + 1))
    row = 256 + 2 * pad
    zoom_row = max(s * z for s, z in zooms) + 2 * pad
    sheet = Image.new("RGB", (width, 2 * row + zoom_row), (243, 243, 243))
    sheet.paste((32, 32, 32), (0, row, width, 2 * row))
    sheet.paste((128, 128, 128), (0, 2 * row, width, 2 * row + zoom_row))
    for top in (0, row):
        x = pad
        for s in shown:
            sheet.paste(images[s], (x, top + (row - s) // 2), images[s])
            x += s + pad
    x = pad
    for s, z in zooms:
        big = images[s].resize((s * z, s * z), Image.Resampling.NEAREST)
        sheet.paste(big, (x, 2 * row + pad), big)
        x += s * z + pad
    sheet.save(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preview", type=Path, help="also save a preview sheet to this PNG file")
    args = parser.parse_args()
    images = {size: render(size) for size in SIZES}
    others = [images[s] for s in SIZES if s != 256]
    images[256].save(ICO_PATH, format="ICO", sizes=[(s, s) for s in SIZES], append_images=others)
    print(f"Saved {ICO_PATH} ({ICO_PATH.stat().st_size // 1024} KB, {len(SIZES)} sizes)")
    if args.preview:
        preview(images, args.preview)
        print(f"Preview: {args.preview}")


if __name__ == "__main__":
    main()
