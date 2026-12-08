"""Jeeb Tool Relay logo: a white chat bubble on a blue rounded square, with a two-arrow loop inside.
Usage: python make_logo.py <out_dir>   -> icon.png (1024), icon.icns, icon.ico, icon-256.png
"""
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFilter

S = 1024  # final size
K = 4  # supersampling
W = S * K

TOP = (77, 163, 255)  # gradient top
BOTTOM = (28, 92, 204)  # gradient bottom
ARROW = (31, 104, 214)


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def rounded_mask(size, radius):
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return m


def arrow_arc(d, cx, cy, r, start, end, width, head, color):
    """Arc from angle start to end (degrees, clockwise in screen space) with an arrowhead at the end."""
    ro = r + width / 2  # PIL draws a wide arc inward from its box, so centre the stroke on r
    box = (cx - ro, cy - ro, cx + ro, cy + ro)
    d.arc(box, start, end, fill=color, width=width)
    # round cap at the start
    a0 = math.radians(start)
    sx, sy = cx + r * math.cos(a0), cy + r * math.sin(a0)
    d.ellipse((sx - width / 2, sy - width / 2, sx + width / 2, sy + width / 2), fill=color)
    # arrowhead at the end, pointing along the direction of travel (clockwise)
    a1 = math.radians(end)
    ex, ey = cx + r * math.cos(a1), cy + r * math.sin(a1)
    tx, ty = -math.sin(a1), math.cos(a1)  # tangent, clockwise
    nx, ny = math.cos(a1), math.sin(a1)  # outward normal
    tip = (ex + tx * head * 0.95, ey + ty * head * 0.95)
    back = (ex - tx * head * 0.25, ey - ty * head * 0.25)
    left = (back[0] + nx * head * 0.8, back[1] + ny * head * 0.8)
    right = (back[0] - nx * head * 0.8, back[1] - ny * head * 0.8)
    d.polygon([tip, left, right], fill=color)


def draw():
    # background: vertical gradient in a rounded square (macOS-style margins so it sits well in the Dock)
    bg = Image.new("RGB", (W, W))
    gd = ImageDraw.Draw(bg)
    for y in range(W):
        gd.line([(0, y), (W, y)], fill=lerp(TOP, BOTTOM, y / (W - 1)))
    inset = int(W * 0.09)
    side = W - 2 * inset
    img = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    img.paste(bg.crop((inset, inset, inset + side, inset + side)), (inset, inset), rounded_mask(side, int(side * 0.225)))

    # soft shadow under the bubble
    bubble = Image.new("L", (W, W), 0)
    bd = ImageDraw.Draw(bubble)
    bx0, by0, bx1, by1 = int(W * 0.22), int(W * 0.24), int(W * 0.78), int(W * 0.70)
    bd.rounded_rectangle((bx0, by0, bx1, by1), radius=int(W * 0.13), fill=255)
    # tail at the bottom left
    bd.polygon(
        [(int(W * 0.31), by1 - int(W * 0.06)), (int(W * 0.27), int(W * 0.80)), (int(W * 0.45), by1 - int(W * 0.01))],
        fill=255,
    )
    shadow = bubble.filter(ImageFilter.GaussianBlur(W * 0.018))
    shade = Image.new("RGBA", (W, W), (10, 40, 110, 0))
    shade.putalpha(shadow.point(lambda v: int(v * 0.35)))
    img.alpha_composite(shade, (0, int(W * 0.012)))
    white = Image.new("RGBA", (W, W), (255, 255, 255, 255))
    img.paste(white, (0, 0), bubble)

    # the loop: two arrows chasing each other round the middle of the bubble
    d = ImageDraw.Draw(img)
    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
    r = W * 0.135
    width = int(W * 0.045)
    head = W * 0.07
    arrow_arc(d, cx, cy, r, 200, 330, width, head, ARROW)
    arrow_arc(d, cx, cy, r, 20, 150, width, head, ARROW)

    return img.resize((S, S), Image.LANCZOS)


def main(out):
    os.makedirs(out, exist_ok=True)
    img = draw()
    img.save(os.path.join(out, "icon.png"))
    img.resize((256, 256), Image.LANCZOS).save(os.path.join(out, "icon-256.png"))
    img.save(os.path.join(out, "icon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    img.save(os.path.join(out, "icon.icns"))
    print("wrote", out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
