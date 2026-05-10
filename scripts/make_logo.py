"""Generate the AuthBridge logo as a PNG.

Design notes:
- 512x512 square (Marketplace listings render small; this scales clean)
- Deep teal background — clinical/professional, not consumer-y
- White bridge silhouette inscribed in a circle (the "Auth-Bridge" metaphor)
- "AB" monogram bottom-center as a fallback when the bridge is too small
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "assets" / "authbridge_logo.png"
SIZE = 512


def _font(size: int) -> ImageFont.FreeTypeFont:
    """Load a sane sans-serif font; fall back to PIL default if none available."""
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
        "/Library/Fonts/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default(size=size)


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)

    # Brand palette
    bg = (16, 84, 109)        # deep teal
    bg_dark = (11, 60, 78)    # darker teal for shading
    accent = (255, 255, 255)  # white
    accent_dim = (235, 245, 250)

    img = Image.new("RGB", (SIZE, SIZE), bg)
    d = ImageDraw.Draw(img)

    # Subtle radial darkening on edges (drawn as concentric rings)
    for r in range(SIZE // 2, SIZE // 4, -8):
        shade = tuple(
            int(bg[i] + (bg_dark[i] - bg[i]) * (1 - (r - SIZE // 4) / (SIZE // 4)))
            for i in range(3)
        )
        d.ellipse(
            [SIZE // 2 - r, SIZE // 2 - r, SIZE // 2 + r, SIZE // 2 + r],
            outline=shade,
            width=4,
        )

    # Inner white circle (medallion)
    pad = 56
    d.ellipse([pad, pad, SIZE - pad, SIZE - pad], fill=bg, outline=accent, width=8)

    # Bridge silhouette — two arches + roadway
    cx = SIZE // 2
    base_y = int(SIZE * 0.62)
    deck_h = 14

    # Roadway (horizontal slab)
    d.rectangle(
        [pad + 24, base_y - deck_h // 2, SIZE - pad - 24, base_y + deck_h // 2],
        fill=accent,
    )

    # Two arches
    arch_w = int((SIZE - 2 * pad - 80) / 2)
    arch_h = int(SIZE * 0.18)
    left_x = pad + 40
    right_x = SIZE - pad - 40 - arch_w
    for x0 in (left_x, right_x):
        # Arch outline (semicircle below the deck would be wrong; we want above the deck)
        d.arc(
            [x0, base_y - arch_h, x0 + arch_w, base_y + arch_h],
            start=180,
            end=0,
            fill=accent,
            width=10,
        )

    # Two pylons (tall vertical bars supporting the bridge)
    pylon_w = 18
    pylon_top = base_y - int(SIZE * 0.22)
    for x_center in (pad + 40 + arch_w // 2, SIZE - pad - 40 - arch_w // 2):
        d.rectangle(
            [x_center - pylon_w // 2, pylon_top, x_center + pylon_w // 2, base_y - deck_h // 2],
            fill=accent,
        )

    # Suspension cables (V-pattern from each pylon top to the deck)
    for x_center in (pad + 40 + arch_w // 2, SIZE - pad - 40 - arch_w // 2):
        for offset in (-arch_w // 3, -arch_w // 6, arch_w // 6, arch_w // 3):
            d.line(
                [
                    (x_center, pylon_top + 4),
                    (x_center + offset, base_y - deck_h // 2),
                ],
                fill=accent_dim,
                width=2,
            )

    # Wordmark beneath — "AuthBridge"
    font = _font(54)
    text = "AuthBridge"
    bbox = d.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    text_y = int(SIZE * 0.78)
    d.text(((SIZE - tw) // 2, text_y - bbox[1]), text, fill=accent, font=font)

    # Subtle tagline beneath the wordmark
    sub_font = _font(22)
    sub = "Autonomous Prior Authorization"
    bbox2 = d.textbbox((0, 0), sub, font=sub_font)
    sw = bbox2[2] - bbox2[0]
    d.text(
        ((SIZE - sw) // 2, text_y + th + 10),
        sub,
        fill=accent_dim,
        font=sub_font,
    )

    img.save(OUT, format="PNG", optimize=True)
    print(f"  wrote {OUT}  ({OUT.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
