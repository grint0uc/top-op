"""Draw the icon (packaging/icon.svg is the same design) for the extension bundle and the plugin.

uv run python packaging/make_icon.py   (needs only Pillow, which matplotlib already pulls in)
Writes packaging/mcpb/icon.png (Claude Desktop extension) and plugin/.claude-plugin/icon.png
(Claude Code plugin), both 512x512 PNG: the size both directories ask for.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
OUT = [HERE / "mcpb" / "icon.png", HERE.parent / "plugin" / ".claude-plugin" / "icon.png"]
OUT_SIZE = 512
SIZE = 1024
BG = (22, 33, 62, 255)
STRUT = (245, 166, 35, 255)
SUPPORT = (120, 180, 255, 255)

# a topology-optimised arch bridge: nodes on a 1024 canvas, struts between them
NODES = {
    "a": (176, 614), "b": (336, 614), "c": (512, 614), "d": (688, 614), "e": (848, 614),
    "p": (256, 430), "q": (400, 310), "r": (624, 310), "s": (768, 430),
}  # fmt: skip
STRUTS = [
    ("a", "b"), ("b", "c"), ("c", "d"), ("d", "e"),
    ("a", "p"), ("p", "q"), ("q", "r"), ("r", "s"), ("s", "e"),
    ("p", "b"), ("b", "q"), ("q", "c"), ("c", "r"), ("r", "d"), ("d", "s"),
]  # fmt: skip
WIDTH = 46


def draw(size: int = SIZE) -> Image.Image:
    k = 4  # supersample, then downscale for smooth edges
    s = SIZE * k
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = 64 * k
    d.rounded_rectangle((m, m, s - m, s - m), radius=200 * k, fill=BG)
    pts = {n: (x * k, y * k) for n, (x, y) in NODES.items()}
    w = WIDTH * k
    for u, v in STRUTS:
        d.line((pts[u], pts[v]), fill=STRUT, width=w)
    for x, y in pts.values():
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=STRUT)
    for n in ("a", "e"):  # supports
        x, y = pts[n]
        tri = [(x, y + 20 * k), (x - 64 * k, y + 110 * k), (x + 64 * k, y + 110 * k)]
        d.polygon(tri, fill=SUPPORT)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    img = draw(OUT_SIZE)
    for path in OUT:
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path, optimize=True)
        print("wrote", path.relative_to(HERE.parent))


if __name__ == "__main__":
    main()
