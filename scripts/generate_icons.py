"""Genera assets/resetx.ico (multi-tamaño) y assets/resetx.png.

Se dibuja a 8x y se reduce con LANCZOS para bordes suaves. Los tamaños
pequeños (<= 32 px) usan una variante sin el aro para que la X se lea bien.
"""
from __future__ import annotations

import math
import os

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")

TOP_LEFT = (37, 99, 235)      # #2563eb
BOTTOM_RIGHT = (6, 182, 212)  # #06b6d4
WHITE = (255, 255, 255, 255)
SS = 8


def _gradient(size: int) -> Image.Image:
    vertical = Image.linear_gradient("L")
    mask = Image.blend(vertical, vertical.transpose(Image.Transpose.ROTATE_90).transpose(Image.Transpose.FLIP_LEFT_RIGHT), 0.5)
    mask = mask.resize((size, size))
    a = Image.new("RGBA", (size, size), TOP_LEFT + (255,))
    b = Image.new("RGBA", (size, size), BOTTOM_RIGHT + (255,))
    return Image.composite(b, a, mask)


def _round_line(draw: ImageDraw.ImageDraw, p1, p2, width: int, fill) -> None:
    draw.line((p1, p2), fill=fill, width=width)
    r = width / 2
    for x, y in (p1, p2):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def _render(size: int, ring: bool) -> Image.Image:
    s = size * SS
    tile = _gradient(s)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 0.23), fill=255)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    img.paste(tile, (0, 0), mask)

    d = ImageDraw.Draw(img)
    c = s / 2
    if ring:
        r = s * 0.31
        w = int(s * 0.075)
        start, end = -50, 230
        d.arc((c - r, c - r, c + r, c + r), start=start, end=end, fill=WHITE, width=w)
        a0 = math.radians(start)
        cap = (c + (r - w / 2) * math.cos(a0), c + (r - w / 2) * math.sin(a0))
        d.ellipse((cap[0] - w / 2, cap[1] - w / 2, cap[0] + w / 2, cap[1] + w / 2), fill=WHITE)
        a1 = math.radians(end)
        tip_r = r - w / 2
        base = (c + tip_r * math.cos(a1), c + tip_r * math.sin(a1))
        tangent = (-math.sin(a1), math.cos(a1))
        normal = (math.cos(a1), math.sin(a1))
        head = w * 1.25
        d.polygon([
            (base[0] + normal[0] * head, base[1] + normal[1] * head),
            (base[0] - normal[0] * head, base[1] - normal[1] * head),
            (base[0] + tangent[0] * head * 1.3, base[1] + tangent[1] * head * 1.3),
        ], fill=WHITE)
        k, xw = s * 0.12, int(s * 0.085)
    else:
        k, xw = s * 0.22, int(s * 0.15)

    _round_line(d, (c - k, c - k), (c + k, c + k), xw, WHITE)
    _round_line(d, (c + k, c - k), (c - k, c + k), xw, WHITE)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    os.makedirs(ASSETS, exist_ok=True)
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
    images = [_render(sz, ring=sz > 32) for sz in sizes]
    big = images[-1]
    big.save(os.path.join(ASSETS, "resetx.png"), "PNG", optimize=True)
    big.save(
        os.path.join(ASSETS, "resetx.ico"),
        format="ICO",
        sizes=[(sz, sz) for sz in sizes],
        append_images=images[:-1],
    )
    _render(64, ring=True).save(os.path.join(ROOT, "webui", "logo.png"), "PNG", optimize=True)
    print(f"Iconos generados en {ASSETS}")


if __name__ == "__main__":
    main()
