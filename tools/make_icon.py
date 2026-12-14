"""Generate the PowerMax brand icons (needs Pillow). Run from the repo root:

    .venv/bin/python tools/make_icon.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path("custom_components/powermax/brand")
S = 1024  # draw large, then downscale for smooth edges


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def render(dark: bool) -> Image.Image:
    top, bottom = ((18, 140, 126), (10, 70, 96)) if not dark else ((22, 60, 72), (10, 24, 40))
    # vertical gradient background
    bg = Image.new("RGBA", (S, S))
    px = bg.load()
    for y in range(S):
        c = lerp(top, bottom, y / (S - 1)) + (255,)
        for x in range(S):
            px[x, y] = c
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=S // 5, fill=255)
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    img.paste(bg, (0, 0), mask)

    d = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    # battery body (landscape) with terminal nub on the right
    bx0, by0, bx1, by1 = 170, 310, 800, 714
    d.rounded_rectangle((bx0, by0, bx1, by1), radius=70, fill=white)
    d.rounded_rectangle((800, 430, 870, 594), radius=30, fill=white)
    # hollow interior showing the background gradient colour
    inset = 38
    d.rounded_rectangle(
        (bx0 + inset, by0 + inset, bx1 - inset, by1 - inset), radius=44, fill=lerp(top, bottom, 0.5) + (255,)
    )
    # charge bars (3 of 4 filled)
    bar_w, gap = 98, 26
    x = bx0 + inset + 34
    for i in range(4):
        fill = (126, 231, 135, 255) if i < 3 else (255, 255, 255, 70)
        d.rounded_rectangle((x, by0 + inset + 34, x + bar_w, by1 - inset - 34), radius=22, fill=fill)
        x += bar_w + gap
    # lightning bolt across the battery
    bolt = [(560, 150), (350, 530), (500, 530), (440, 874), (700, 440), (540, 440), (620, 150)]
    d.polygon(bolt, fill=(255, 196, 40, 255), outline=(255, 255, 255, 255), width=14)
    return img


OUT.mkdir(parents=True, exist_ok=True)
for dark in (False, True):
    img = render(dark)
    prefix = "dark_" if dark else ""
    img.resize((256, 256), Image.LANCZOS).save(OUT / f"{prefix}icon.png", optimize=True)
    img.resize((512, 512), Image.LANCZOS).save(OUT / f"{prefix}icon@2x.png", optimize=True)
print("wrote", sorted(p.name for p in OUT.iterdir()))
