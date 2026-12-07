"""Genera webui/icons/<id>.png (64 px) para cada app del catálogo.

Se ejecuta en desarrollo (necesita Pillow); el ejecutable solo sirve los PNG.
Los iconos que faltan se descargan del favicon del dominio de la app.
"""
import io
import json
import os
import sys
import urllib.request

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "webui", "icons")
SIZE = 64


def fetch(url: str) -> Image.Image | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        data = urllib.request.urlopen(req, timeout=10).read()
        img = Image.open(io.BytesIO(data))
        if getattr(img, "n_frames", 1) > 1 or img.format == "ICO":
            sizes = sorted(img.info.get("sizes", [img.size]), key=lambda s: s[0])
            img.size = sizes[-1] if sizes else img.size
        return img if img.size[0] >= 32 else None
    except Exception:
        return None


def normalize(img: Image.Image) -> Image.Image:
    img = img.convert("RGBA")
    bbox = img.getchannel("A").getbbox()
    if bbox:
        img = img.crop(bbox)
    w, h = img.size
    side = max(w, h)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(img, ((side - w) // 2, (side - h) // 2))
    return square.resize((SIZE, SIZE), Image.LANCZOS)


def main(force: bool = False):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(ROOT, "data", "apps_database.json"), encoding="utf-8") as f:
        db = json.load(f)
    apps = [a for c in db["categorias"] for a in c["apps"]]
    missing = []
    for a in apps:
        dest = os.path.join(OUT, a["id"] + ".png")
        if os.path.exists(dest) and not force:
            continue
        img = None
        if a.get("dominio"):
            domain = a["dominio"].split("/")[0]
            img = fetch(f"https://www.google.com/s2/favicons?domain={domain}&sz=128") \
                or fetch(f"https://icons.duckduckgo.com/ip3/{domain}.ico")
        if img is None:
            missing.append(a["id"])
            continue
        normalize(img).save(dest, "PNG", optimize=True)
    valid = {a["id"] + ".png" for a in apps}
    for name in os.listdir(OUT):
        if name not in valid:
            os.remove(os.path.join(OUT, name))
    total = sum(os.path.getsize(os.path.join(OUT, n)) for n in os.listdir(OUT))
    print(f"{len(os.listdir(OUT))} iconos, {total / 1024:.0f} KB. Sin icono: {missing or 'ninguno'}")


if __name__ == "__main__":
    main(force="--force" in sys.argv)
