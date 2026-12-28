"""Generate the Folded Frame mark for the browser and Windows app."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
GRID = 64
RADIUS = 15
COBALT = "#2444C6"
IVORY = "#F8F7EF"
SKY = "#A6C9FF"

# The opening at the upper right leaves a separate registration square.
# The uprights fold into the W rather than enclosing a separate letter.
FRAME = (
    (40, 12),
    (12, 12),
    (12, 34),
    (20, 52),
    (26, 52),
    (32, 44),
    (38, 52),
    (44, 52),
    (52, 34),
    (52, 26),
    (44, 26),
    (44, 33),
    (40, 42),
    (32, 32),
    (24, 42),
    (20, 33),
    (20, 20),
    (40, 20),
)
SQUARE = (44, 12, 52, 20)
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def svg() -> str:
    points = " ".join(f"{x},{y}" for x, y in FRAME)
    x0, y0, x1, y1 = SQUARE
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {GRID} {GRID}" role="img" aria-labelledby="title desc">
  <title id="title">Frame Our Work</title>
  <desc id="desc">An ivory frame folds into a W beneath a sky-blue corner square on cobalt.</desc>
  <rect width="{GRID}" height="{GRID}" rx="{RADIUS}" fill="{COBALT}"/>
  <polygon points="{points}" fill="{IVORY}"/>
  <rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="{SKY}"/>
</svg>
'''


def render(size: int) -> Image.Image:
    scale = 16
    dim = GRID * scale
    canvas = Image.new("RGBA", (dim, dim))
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((0, 0, dim - 1, dim - 1), radius=RADIUS * scale, fill=COBALT)
    draw.polygon([(x * scale, y * scale) for x, y in FRAME], fill=IVORY)
    x0, y0, x1, y1 = SQUARE
    draw.rectangle((x0 * scale, y0 * scale, x1 * scale - 1, y1 * scale - 1), fill=SKY)
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    targets = (ROOT / "assets", ROOT / "fow" / "web")
    source = svg().encode("utf-8")
    master, *frames = [render(size) for size in reversed(SIZES)]
    ico = targets[0] / "fow.ico"
    master.save(ico, sizes=[(size, size) for size in SIZES], append_images=frames)
    (targets[1] / "fow.ico").write_bytes(ico.read_bytes())
    for target in targets:
        (target / "icon.svg").write_bytes(source)


if __name__ == "__main__":
    main()
