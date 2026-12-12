#!/usr/bin/env python3
"""Generate the PWA icons at build time so no binary assets live in git.

Draws the 語 kanji (white) and a teal accent bar on a dark slate
background, matching the app theme (#111827). Produces:

    static/icon-192.png           rounded corners, transparent outside
    static/icon-512.png           rounded corners, transparent outside
    static/icon-maskable-512.png  full bleed, content in the maskable safe zone
    static/apple-touch-icon.png   180x180 full bleed (iOS applies its own mask)

Requires Pillow and a CJK font (e.g. fonts-noto-cjk). Override the font
with ICON_FONT=/path/to/font.ttc. Usage:

    python3 tools/generate_icons.py [output_dir]   # default: static/
"""

import os
import sys

from PIL import Image, ImageDraw, ImageFont

BG = (17, 24, 39, 255)        # #111827 slate
FG = (243, 244, 246, 255)     # #f3f4f6 near-white
ACCENT = (45, 212, 191, 255)  # #2dd4bf teal
GLYPH = "語"
SS = 4  # supersampling factor for smooth edges

FONT_CANDIDATES = [
    os.environ.get("ICON_FONT", ""),
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
]


def find_font():
    for path in FONT_CANDIDATES:
        if path and os.path.exists(path):
            return path
    raise SystemExit(
        "error: no CJK font found. Install fonts-noto-cjk "
        "(apt-get install -y fonts-noto-cjk) or set ICON_FONT to a "
        "font file containing 語."
    )


def draw_icon(size, font_path, rounded, content_scale=1.0):
    """Render one icon at `size`x`size`.

    content_scale < 1 shrinks the glyph/bar toward the centre; used for
    the maskable icon so nothing important falls outside the safe zone
    (the central 80% circle) when the OS applies its mask.
    """
    px = size * SS
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    if rounded:
        d.rounded_rectangle([0, 0, px - 1, px - 1], radius=int(px * 0.22), fill=BG)
    else:
        d.rectangle([0, 0, px, px], fill=BG)

    cx = cy = px / 2
    # Glyph: fit 語 into a box ~52% of the canvas wide, centred a bit
    # above middle to leave room for the accent bar.
    target_w = px * 0.52 * content_scale
    font_size = int(target_w)  # CJK glyphs are ~1em wide; refine below
    font = ImageFont.truetype(font_path, font_size)
    bbox = d.textbbox((0, 0), GLYPH, font=font)
    gw, gh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    font = ImageFont.truetype(font_path, max(1, int(font_size * target_w / gw)))
    bbox = d.textbbox((0, 0), GLYPH, font=font)
    gw, gh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    glyph_cy = cy - px * 0.07 * content_scale
    d.text(
        (cx - gw / 2 - bbox[0], glyph_cy - gh / 2 - bbox[1]),
        GLYPH,
        font=font,
        fill=FG,
    )

    # Accent bar under the glyph.
    bar_w = px * 0.64 * content_scale
    bar_h = px * 0.045 * content_scale
    bar_y = cy + px * 0.30 * content_scale
    d.rounded_rectangle(
        [cx - bar_w / 2, bar_y, cx + bar_w / 2, bar_y + bar_h],
        radius=bar_h / 2,
        fill=ACCENT,
    )

    return img.resize((size, size), Image.LANCZOS)


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else "static"
    os.makedirs(out_dir, exist_ok=True)
    font_path = find_font()
    icons = [
        ("icon-192.png", draw_icon(192, font_path, rounded=True)),
        ("icon-512.png", draw_icon(512, font_path, rounded=True)),
        ("icon-maskable-512.png",
         draw_icon(512, font_path, rounded=False, content_scale=0.78)),
        ("apple-touch-icon.png", draw_icon(180, font_path, rounded=False)),
    ]
    for name, img in icons:
        path = os.path.join(out_dir, name)
        img.save(path, "PNG", optimize=True)
        print(f"wrote {path} ({img.width}x{img.height})")


if __name__ == "__main__":
    main()
