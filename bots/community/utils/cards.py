"""Metis welcome + boost card renderer (Pillow).

Both cards reuse the Metis Computer-Use overlay: a soft, wavy edge band with a
drifting dot grid shown on every monitor while Metis controls a computer
(Metis-Apps desktop/computer-use-overlay.cjs). The join card uses the normal grey
--primary edge (#d4d4d4); the boost card uses the white "Metis Assistant" edge plus
an iridescent boost sheen, a laurel wreath and a metallic headline.
Rendering is CPU bound - call via asyncio.to_thread.
"""
from __future__ import annotations

import io
import math
import os
import random
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Optional, Sequence

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

try:
    from fontTools.ttLib import TTFont
except Exception:  # pragma: no cover
    TTFont = None  # type: ignore

ASSETS = Path(os.getenv("METIS_ASSETS_DIR") or Path(__file__).resolve().parents[3] / "assets")
FONTS = ASSETS / "fonts"
BRAND = ASSETS / "brand"

W, H = 1600, 600
CARD_RADIUS = 44
BG = (20, 20, 20)
PRIMARY = (212, 212, 212)
FG = (244, 244, 245)
MUTED = (176, 176, 176)
BORDER = (53, 53, 53)
BOOST_PINK = (255, 115, 250)
BOOST_VIOLET = (155, 92, 255)
BOOST_CYAN = (127, 231, 255)

FONT_FILES = {
    "sans": "Geist-Regular.ttf",
    "sans_semibold": "Geist-SemiBold.ttf",
    "sans_heavy": "Geist-ExtraBold.ttf",
    "mono": "GeistMono-Medium.ttf",
    "display": "Cinzel-Black.ttf",
    "display_bold": "Cinzel-Bold.ttf",
    "serif_italic": "CormorantGaramond-SemiBoldItalic.ttf",
}
FALLBACKS = [
    FONTS / "DejaVuSans-Bold.ttf",
    FONTS / "DejaVuSans.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
]


def _font_path(key: str) -> Optional[Path]:
    name = FONT_FILES.get(key)
    candidates = [FONTS / name] if name else []
    if key == "sans_heavy":
        candidates.append(FONTS / "Geist-Bold.ttf")
    for c in candidates:
        if c.exists():
            return c
    for c in FALLBACKS:
        if c.exists():
            return c
    return None


@lru_cache(maxsize=64)
def font(key: str, size: int):
    path = _font_path(key)
    if path is None:
        return ImageFont.load_default(size=size)
    return ImageFont.truetype(str(path), size)


@lru_cache(maxsize=16)
def _cmap(path: str) -> frozenset:
    if TTFont is None:
        return frozenset()
    try:
        tt = TTFont(path, fontNumber=0, lazy=True)
        return frozenset(tt.getBestCmap().keys())
    except Exception:
        return frozenset()


def font_for_text(key: str, size: int, text: str):
    paths = [p for p in [_font_path(key), *FALLBACKS] if p and p.exists()]
    for p in paths:
        cmap = _cmap(str(p))
        if not cmap or all(ord(ch) in cmap or ch.isspace() for ch in text):
            return ImageFont.truetype(str(p), size)
    return font(key, size)


def _font_has(key: str, text: str) -> bool:
    p = _font_path(key)
    if not p:
        return False
    cmap = _cmap(str(p))
    return bool(cmap) and all(ord(c) in cmap for c in text)


def clean_name(name: str, fallback: str = "New Member") -> str:
    name = re.sub(r"<[^>]+>", "", name or "")
    name = unicodedata.normalize("NFKC", name)
    out = []
    for ch in name:
        cat = unicodedata.category(ch)
        if cat.startswith("C") or cat == "So" or ord(ch) > 0xFFFF:
            continue
        out.append(ch)
    cleaned = re.sub(r"\s+", " ", "".join(out)).strip()
    return cleaned or fallback


def fit_text(draw, text, key, max_size, min_size, max_w):
    size = max_size
    while size >= min_size:
        f = font_for_text(key, size, text)
        if draw.textlength(text, font=f) <= max_w:
            return text, f
        size -= 4
    f = font_for_text(key, min_size, text)
    t = text
    while t and draw.textlength(t + "…", font=f) > max_w:
        t = t[:-1]
    return (t.rstrip() + "…") if t else "…", f


def lerp(a, b, t):
    return a + (b - a) * t


def lerp_color(c1, c2, t):
    return tuple(int(round(lerp(a, b, t))) for a, b in zip(c1, c2))


def gradient_stops(stops: Sequence, t: float):
    t = max(0.0, min(1.0, t))
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        if t <= p1:
            return lerp_color(c0, c1, 0 if p1 == p0 else (t - p0) / (p1 - p0))
    return stops[-1][1]


def vertical_gradient(size, stops):
    w, h = size
    col = Image.new("RGB", (1, h))
    for y in range(h):
        col.putpixel((0, y), gradient_stops(stops, y / max(1, h - 1)))
    return col.resize((w, h))


def horizontal_gradient(size, stops):
    w, h = size
    row = Image.new("RGB", (w, 1))
    for x in range(w):
        row.putpixel((x, 0), gradient_stops(stops, x / max(1, w - 1)))
    return row.resize((w, h))


def radial_glow(size, center, radii, color, alpha):
    g = Image.radial_gradient("L").resize((max(1, int(radii[0] * 2)), max(1, int(radii[1] * 2))))
    # radial_gradient is ~181 (not 255) at the box edge; map distance 0..180 -> 1..0 so the glow
    # fades to zero inside its box instead of ending in a hard rectangular step.
    g = g.point(lambda v: int(alpha * max(0.0, 1 - v / 180) ** 1.5))
    mask = Image.new("L", size, 0)
    mask.paste(g, (int(center[0] - radii[0]), int(center[1] - radii[1])))
    layer = Image.new("RGBA", size, tuple(color) + (0,))
    layer.putalpha(mask)
    return layer


def rounded_mask(size, radius, scale=4):
    w, h = size
    m = Image.new("L", (w * scale, h * scale), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w * scale - 1, h * scale - 1), radius * scale, fill=255)
    return m.resize(size, Image.LANCZOS)


def circle_mask(d, scale=4):
    m = Image.new("L", (d * scale, d * scale), 0)
    ImageDraw.Draw(m).ellipse((0, 0, d * scale - 1, d * scale - 1), fill=255)
    return m.resize((d, d), Image.LANCZOS)


def draw_tracked(draw, xy, text, fnt, fill, tracking=0.0):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill)
        x += draw.textlength(ch, font=fnt) + tracking
    return x - tracking


def tracked_width(draw, text, fnt, tracking=0.0):
    return sum(draw.textlength(ch, font=fnt) for ch in text) + tracking * max(0, len(text) - 1)


def grain(size, strength=7):
    noise = Image.effect_noise(size, 40).point(lambda v: max(0, min(255, v)))
    alpha = noise.point(lambda v: int(abs(v - 128) / 128 * strength * 3))
    return Image.merge("RGBA", (noise, noise, noise, alpha))


def _rounded_rect_samples(x0, y0, x1, y1, r, step=6.0):
    pts = []

    def seg_line(ax, ay, bx, by, nx, ny):
        n = max(1, int(math.hypot(bx - ax, by - ay) / step))
        for i in range(n):
            f = i / n
            pts.append((ax + (bx - ax) * f, ay + (by - ay) * f, nx, ny))

    def seg_arc(cx, cy, a0, a1):
        n = max(2, int(abs(a1 - a0) * r / step))
        for i in range(n):
            a = a0 + (a1 - a0) * i / n
            pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r, -math.cos(a), -math.sin(a)))

    seg_line(x0 + r, y0, x1 - r, y0, 0, 1)
    seg_arc(x1 - r, y0 + r, -math.pi / 2, 0)
    seg_line(x1, y0 + r, x1, y1 - r, -1, 0)
    seg_arc(x1 - r, y1 - r, 0, math.pi / 2)
    seg_line(x1 - r, y1, x0 + r, y1, 0, -1)
    seg_arc(x0 + r, y1 - r, math.pi / 2, math.pi)
    seg_line(x0, y1 - r, x0, y0 + r, 1, 0)
    seg_arc(x0 + r, y0 + r, math.pi, 1.5 * math.pi)
    total = len(pts)
    return [(x, y, nx, ny, i / total) for i, (x, y, nx, ny) in enumerate(pts)]


@lru_cache(maxsize=8)
def _dot_tile(cell, radius, color):
    s = 8
    t = Image.new("RGBA", (cell * s, cell * s), color + (0,))
    c = cell * s * 3 / 8
    ImageDraw.Draw(t).ellipse((c - radius * s, c - radius * s, c + radius * s, c + radius * s), fill=color + (255,))
    return t.resize((cell, cell), Image.LANCZOS)


def dot_field(size, cell, radius, color, offset=(0, 0)):
    w, h = size
    tile = _dot_tile(cell, radius, tuple(color))
    field = Image.new("RGBA", (w + cell * 2, h + cell * 2), tuple(color) + (0,))
    for y in range(0, h + cell * 2, cell):
        for x in range(0, w + cell * 2, cell):
            field.paste(tile, (x, y))
    ox, oy = int(offset[0]) % cell, int(offset[1]) % cell
    return field.crop((cell - ox, cell - oy, cell - ox + w, cell - oy + h))


def edge_mask(size, phase=0.0, band=34.0, strength=1.0, inset=10, radius=CARD_RADIUS - 6, blur=7):
    """White = visible edge band (overlay's blurred wavy interior path, inverted)."""
    w, h = size
    samples = _rounded_rect_samples(inset, inset, w - inset, h - inset, radius)
    waves = max(3, round(2 * (w + h) / 650))
    tau = 2 * math.pi
    poly = []
    for x, y, nx, ny, t in samples:
        disp = 3 * math.sin(tau * waves * t - phase) + 1.5 * math.sin(tau * (waves + 3) * t + phase * 0.7)
        d = band + disp * 2.4 * strength
        poly.append((x + nx * d, y + ny * d))
    m = Image.new("L", size, 255)
    ImageDraw.Draw(m).polygon(poly, fill=0)
    return m.filter(ImageFilter.GaussianBlur(blur))


def computer_use_edge(size, color=PRIMARY, phase=0.0, band=34.0, strength=1.0, fill_alpha=0.28,
                      dot_alpha=0.95, dot_offset=(0, 0), tint=None):
    mask = edge_mask(size, phase=phase, band=band, strength=strength)
    base_rgb = tint if tint is not None else Image.new("RGB", size, tuple(color))
    fill = base_rgb.convert("RGBA")
    fill.putalpha(mask.point(lambda v: int(v * fill_alpha)))
    dots = dot_field(size, 11, 1.7, (255, 255, 255), dot_offset)
    dots_rgb = base_rgb.convert("RGBA")
    dots_rgb.putalpha(ImageChops.multiply(dots.getchannel("A"), mask).point(lambda v: int(v * dot_alpha)))
    return Image.alpha_composite(fill, dots_rgb)


CURSOR_POLY = [(4.2, 5.0), (16.2, 42.6), (17.6, 44.3), (20.0, 44.6), (22.4, 43.1), (29.8, 25.7),
               (32.0, 22.5), (35.6, 20.2), (48.4, 15.5), (50.5, 12.0), (48.4, 8.1), (7.1, 4.15)]


def metis_cursor(scale=2.4):
    """Metis glass agent cursor (approximation of the overlay SVG)."""
    s = 4
    k = scale * s
    w, h = int(54 * k), int(50 * k)
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    poly = [(x * k, y * k) for x, y in CURSOR_POLY]
    body_mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(body_mask).polygon(poly, fill=255)
    glass = vertical_gradient((w, h), [(0, (42, 55, 63)), (0.45, (18, 28, 34)), (1, (8, 12, 16))]).convert("RGBA")
    glass.putalpha(body_mask.point(lambda v: int(v * 0.86)))
    img = Image.alpha_composite(img, glass)
    d = ImageDraw.Draw(img)
    d.line(poly + [poly[0]], fill=(236, 248, 252, 245), width=int(1.6 * k), joint="curve")
    d.line([(7.35 * k, 5.8 * k), (18.0 * k, 40.9 * k)], fill=(238, 252, 255, 110), width=int(0.9 * k))
    img = img.resize((w // s, h // s), Image.LANCZOS)
    out = Image.new("RGBA", (img.width + 24, img.height + 24), (0, 0, 0, 0))
    out.paste((0, 0, 0, 255), (12, 18), img.getchannel("A").point(lambda v: int(v * 0.55)))
    out = out.filter(ImageFilter.GaussianBlur(6))
    out.alpha_composite(img, (12, 12))
    return out


def notice_pill(label, key, trailing, white=False):
    """Replica of the overlay notice 'Metis is using your computer | [Esc] to cancel'."""
    f_label, f_key, f_trail = font("sans_semibold", 26), font("mono", 20), font("sans", 24)
    tmp = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    lw = tmp.textlength(label, font=f_label)
    kw = tmp.textlength(key, font=f_key) + 18
    tw = tmp.textlength(trailing, font=f_trail)
    pad_x, gap, div = 24, 18, 22
    width = int(pad_x + lw + gap + div + kw + 10 + tw + pad_x)
    height = 58
    s = 3
    img = Image.new("RGBA", (width * s, height * s), (0, 0, 0, 0))
    border = (255, 255, 255, 120) if white else BORDER + (255,)
    ImageDraw.Draw(img).rounded_rectangle((0, 0, width * s - 1, height * s - 1), 22 * s, fill=(20, 20, 20, 240),
                                          outline=border, width=2 * s)
    img = img.resize((width, height), Image.LANCZOS)
    d = ImageDraw.Draw(img)
    x = pad_x
    d.text((x, height / 2), label, font=f_label, fill=FG, anchor="lm")
    x += lw + gap
    d.line((x, 14, x, height - 14), fill=BORDER, width=2)
    x += div
    d.rounded_rectangle((x, 15, x + kw, height - 15), 6, outline=(90, 90, 90), width=2)
    d.text((x + kw / 2, height / 2 + 1), key, font=f_key, fill=FG, anchor="mm")
    x += kw + 10
    d.text((x, height / 2), trailing, font=f_trail, fill=MUTED, anchor="lm")
    out = Image.new("RGBA", (width + 40, height + 40), (0, 0, 0, 0))
    sh = Image.new("L", out.size, 0)
    ImageDraw.Draw(sh).rounded_rectangle((20, 26, width + 20, height + 26), 22, fill=110)
    out.paste((0, 0, 0, 255), (0, 0), sh.filter(ImageFilter.GaussianBlur(10)))
    out.alpha_composite(img, (20, 20))
    return out


def avatar_disc(avatar_bytes, d, fallback_letter="M"):
    img = None
    if avatar_bytes:
        try:
            img = Image.open(io.BytesIO(avatar_bytes))
            img.seek(0)
            img = img.convert("RGBA")
        except Exception:
            img = None
    if img is None:
        img = vertical_gradient((d, d), [(0, (70, 70, 74)), (1, (34, 34, 38))]).convert("RGBA")
        ImageDraw.Draw(img).text((d / 2, d / 2), (fallback_letter or "M")[:1].upper(),
                                 font=font("sans_heavy", int(d * 0.45)), fill=(235, 235, 235), anchor="mm")
    s = min(img.size)
    img = img.crop(((img.width - s) // 2, (img.height - s) // 2, (img.width + s) // 2, (img.height + s) // 2))
    img = img.resize((d, d), Image.LANCZOS)
    img.putalpha(ImageChops.multiply(img.getchannel("A"), circle_mask(d)))
    return img


def ring(d, width, color, alpha=255):
    s = 4
    img = Image.new("RGBA", (d * s, d * s), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((width * s / 2, width * s / 2, d * s - width * s / 2, d * s - width * s / 2),
                                outline=tuple(color) + (alpha,), width=int(width * s))
    return img.resize((d, d), Image.LANCZOS)


def sparkle(size, color=(255, 255, 255), alpha=255):
    s = 4
    S = size * s
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    c = S / 2
    pts = []
    for i in range(8):
        a = -math.pi / 2 + i * math.pi / 4
        r = S * 0.5 if i % 2 == 0 else S * 0.09
        pts.append((c + math.cos(a) * r, c + math.sin(a) * r))
    ImageDraw.Draw(img).polygon(pts, fill=tuple(color) + (alpha,))
    img = img.resize((size, size), Image.LANCZOS)
    return Image.alpha_composite(img.filter(ImageFilter.GaussianBlur(size / 6)), img)


def boost_gem(size):
    s = 4
    S = size * s
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    top, mid, bot = (S * 0.5, S * 0.04), S * 0.42, (S * 0.5, S * 0.96)
    outer = [top, (S * 0.92, mid), bot, (S * 0.08, mid)]
    m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(m).polygon(outer, fill=255)
    grad = vertical_gradient((S, S), [(0, (255, 160, 252)), (0.5, BOOST_PINK), (1, BOOST_VIOLET)]).convert("RGBA")
    grad.putalpha(m)
    img = Image.alpha_composite(img, grad)
    d = ImageDraw.Draw(img)
    d.polygon([top, (S * 0.72, mid), (S * 0.5, S * 0.64), (S * 0.28, mid)], fill=(255, 255, 255, 95))
    d.line(outer + [outer[0]], fill=(255, 235, 255, 230), width=int(S * 0.035), joint="curve")
    img = img.resize((size, size), Image.LANCZOS)
    glow = Image.new("RGBA", (size * 2, size * 2), (0, 0, 0, 0))
    gm = Image.new("L", glow.size, 0)
    gm.paste(img.getchannel("A"), (size // 2, size // 2))
    glow.paste(BOOST_PINK + (255,), (0, 0), gm.filter(ImageFilter.GaussianBlur(size / 4)).point(lambda v: int(v * 0.8)))
    glow.alpha_composite(img, (size // 2, size // 2))
    return glow


def laurel(d, seed=7):
    """Silver laurel wreath around an avatar of diameter d (bigger canvas, centred)."""
    pad = int(d * 0.28)
    S = d + pad * 2
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    c = S / 2
    R = d / 2 + pad * 0.42
    leaf_l, leaf_w = int(d * 0.19), int(d * 0.075)
    rnd = random.Random(seed)

    def leaf(color, alpha):
        s = 4
        L = Image.new("RGBA", (leaf_l * s, leaf_w * s), (0, 0, 0, 0))
        dd = ImageDraw.Draw(L)
        dd.ellipse((0, 0, leaf_l * s - 1, leaf_w * s - 1), fill=tuple(color) + (alpha,))
        dd.line((leaf_l * s * 0.08, leaf_w * s / 2, leaf_l * s * 0.92, leaf_w * s / 2), fill=(40, 40, 44, 120), width=s * 2)
        return L.resize((leaf_l, leaf_w), Image.LANCZOS)

    for side in (-1, 1):
        start, end = (math.radians(105), math.radians(-62)) if side == 1 else (math.radians(75), math.radians(242))
        n = 15
        pts = []
        for i in range(n + 1):
            f = i / n
            a = start + (end - start) * f
            pts.append((c + math.cos(a) * R, c + math.sin(a) * R, a, f))
        ImageDraw.Draw(img).line([(x, y) for x, y, _, _ in pts], fill=(190, 194, 200, 200), width=max(2, d // 90),
                                 joint="curve")
        for x, y, a, f in pts[:-1]:
            col = gradient_stops([(0, (138, 144, 152)), (0.6, (214, 218, 224)), (1, (255, 255, 255))], f)
            # leaves point towards the branch tip (direction of travel along the arc)
            tangent = math.degrees(a) + (-90 if side == 1 else 90)
            for k in (-1, 1):
                L = leaf(col, 235)
                ang = tangent + k * 32 + rnd.uniform(-5, 5)
                rot = L.rotate(-ang, expand=True, resample=Image.BICUBIC)
                off = k * leaf_w * 0.55
                px = x + math.cos(a) * off + math.cos(math.radians(ang)) * leaf_l * 0.45
                py = y + math.sin(a) * off + math.sin(math.radians(ang)) * leaf_l * 0.45
                img.alpha_composite(rot, (int(px - rot.width / 2), int(py - rot.height / 2)))
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sh.paste((0, 0, 0, 255), (0, 4), img.getchannel("A").point(lambda v: int(v * 0.6)))
    return Image.alpha_composite(sh.filter(ImageFilter.GaussianBlur(5)), img)


def metallic_text(text, fnt, tracking=0.0, stops=None, glow_color=(255, 255, 255), glow_alpha=0.35):
    tmp = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    tw = int(tracked_width(tmp, text, fnt, tracking)) + 40
    asc, desc = fnt.getmetrics()
    th = asc + desc + 40
    mask = Image.new("L", (tw, th), 0)
    draw_tracked(ImageDraw.Draw(mask), (20, 20), text, fnt, 255, tracking)
    stops = stops or [(0, (255, 255, 255)), (0.42, (226, 229, 234)), (0.52, (150, 155, 163)),
                      (0.62, (236, 238, 242)), (1, (178, 182, 190))]
    grad = vertical_gradient((tw, th), stops).convert("RGBA")
    grad.putalpha(mask)
    glow = Image.new("RGBA", (tw, th), tuple(glow_color) + (0,))
    glow.putalpha(mask.filter(ImageFilter.GaussianBlur(14)).point(lambda v: int(v * glow_alpha)))
    return Image.alpha_composite(glow, grad)


def wordmark(height, alpha=1.0):
    p = BRAND / "metis-wordmark-white.png"
    if not p.exists():
        return None
    img = Image.open(p).convert("RGBA")
    bbox = img.getchannel("A").getbbox()
    if bbox:
        img = img.crop(bbox)
    img = img.resize((int(img.width * height / img.height), height), Image.LANCZOS)
    if alpha < 1:
        img.putalpha(img.getchannel("A").point(lambda v: int(v * alpha)))
    return img


def chip(text, fnt, fg=FG, bg=(255, 255, 255, 14), outline=(255, 255, 255, 46), pad=(20, 12), tracking=2.0, icon=None):
    tmp = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    tw = tracked_width(tmp, text, fnt, tracking)
    asc, _ = fnt.getmetrics()
    ih = icon.width + 10 if icon else 0
    w, h = int(tw + pad[0] * 2 + ih), int(asc + pad[1] * 2)
    s = 3
    img = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, w * s - 1, h * s - 1), h * s / 2, fill=bg, outline=outline, width=2 * s)
    img = img.resize((w, h), Image.LANCZOS)
    x = pad[0]
    if icon:
        img.alpha_composite(icon, (x, (h - icon.height) // 2))
        x += ih
    draw_tracked(ImageDraw.Draw(img), (x, pad[1] - 1), text, fnt, fg, tracking)
    return img


def _finish(card):
    card.putalpha(ImageChops.multiply(card.getchannel("A"), rounded_mask(card.size, CARD_RADIUS)))
    return card


def _png(img):
    buf = io.BytesIO()
    # optimize=True tries every zlib strategy (~2.6 s on a grain-noise 1600x600 card); level 6 is ~0.3 s.
    img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def render_welcome_card(avatar_bytes, display_name, member_number, inviter_name=None, server_name="Metis") -> bytes:
    size = (W, H)
    name = clean_name(display_name)
    card = Image.new("RGBA", size, BG + (255,))
    card.alpha_composite(vertical_gradient(size, [(0, (24, 24, 25)), (1, (12, 12, 13))]).convert("RGBA"))
    card.alpha_composite(radial_glow(size, (330, 330), (520, 420), (255, 255, 255), 26))
    card.alpha_composite(radial_glow(size, (1350, 90), (520, 300), (190, 200, 210), 14))
    grid = dot_field(size, 22, 1.1, (255, 255, 255))
    grid.putalpha(grid.getchannel("A").point(lambda v: int(v * 0.05)))
    card.alpha_composite(grid)
    card.alpha_composite(computer_use_edge(size, PRIMARY, phase=0.9, band=30, strength=1.0, dot_alpha=0.6))
    num = f"#{member_number:,}".replace(",", ".")
    pill = notice_pill(f"{server_name} is welcoming someone new", num, "member")
    card.alpha_composite(pill, ((W - pill.width) // 2, 34))
    d = 250
    ax, ay = 150, 200
    card.alpha_composite(radial_glow(size, (ax + d / 2, ay + d / 2), (d * 0.9, d * 0.9), (255, 255, 255), 40))
    card.alpha_composite(ring(d + 44, 1.5, (255, 255, 255), 50), (ax - 22, ay - 22))
    card.alpha_composite(ring(d + 14, 3, PRIMARY, 235), (ax - 7, ay - 7))
    card.alpha_composite(avatar_disc(avatar_bytes, d, name), (ax, ay))
    card.alpha_composite(metis_cursor(2.3), (ax + d - 40, ay + d - 52))
    dr = ImageDraw.Draw(card)
    tx = 500
    f_label = font("mono", 26)
    draw_tracked(dr, (tx, 190), "WELCOME TO", f_label, MUTED, tracking=7)
    label_w = tracked_width(dr, "WELCOME TO", f_label, 7)
    wm = wordmark(86)
    if wm:
        card.alpha_composite(wm, (int(tx + label_w + 22), 150))
    else:
        dr.text((tx + label_w + 22, 180), server_name, font=font("serif_italic", 64), fill=FG)
    text, f_name = fit_text(dr, name, "sans_heavy", 104, 54, W - tx - 110)
    dr.text((tx - 4, 318), text, font=f_name, fill=FG, anchor="ls")
    nw = dr.textlength(text, font=f_name)
    sweep = horizontal_gradient((int(max(40, min(nw, 640))), 3), [(0, (255, 255, 255)), (1, (60, 60, 60))]).convert("RGBA")
    sweep.putalpha(horizontal_gradient(sweep.size, [(0, (220, 220, 220)), (1, (0, 0, 0))]).convert("L"))
    card.alpha_composite(sweep, (tx, 344))
    f_meta = font("sans", 32)
    meta = f"You are member {num}"
    dr.text((tx, 378), meta, font=f_meta, fill=MUTED)
    if inviter_name:
        inv = clean_name(inviter_name, "someone")
        dot_x = tx + dr.textlength(meta, font=f_meta) + 22
        dr.ellipse((dot_x - 4, 396, dot_x + 4, 404), fill=(110, 110, 110))
        inv_text, f_inv = fit_text(dr, f"invited by {inv}", "sans", 32, 22, int(W - dot_x - 140))
        dr.text((dot_x + 22, 378), inv_text, font=f_inv, fill=(205, 205, 205))
    f_chip = font("mono", 20)
    x = tx
    for t in ("READ #RULES", "ASK IN #HELP", "SHOW YOUR BUILDS"):
        c = chip(t, f_chip, fg=(215, 215, 215), tracking=2.5)
        card.alpha_composite(c, (x, 470))
        x += c.width + 14
    card.alpha_composite(grain(size, 5))
    return _png(_finish(card))


def _iridescent_tint(size, shift):
    w, h = size
    sw, sh = 200, 76
    small = Image.new("RGB", (sw, sh))
    stops = [(0.0, (255, 255, 255)), (0.18, (255, 190, 252)), (0.33, BOOST_PINK), (0.45, (255, 255, 255)),
             (0.6, BOOST_VIOLET), (0.72, (255, 255, 255)), (0.86, BOOST_CYAN), (1.0, (255, 255, 255))]
    for y in range(sh):
        for x in range(sw):
            a = math.atan2((y - sh / 2) * w / h, x - sw / 2)
            small.putpixel((x, y), gradient_stops(stops, ((a / (2 * math.pi)) + 0.5 + shift) % 1.0))
    return small.resize(size, Image.BICUBIC)


def _lock_overlay(card):
    w, h = card.size
    x0 = 560
    blurred = card.filter(ImageFilter.GaussianBlur(16))
    blurred = Image.alpha_composite(blurred, Image.new("RGBA", card.size, (8, 8, 10, 150)))
    ramp = Image.new("L", card.size, 0)
    ramp.paste(255, (x0, 0, w, h))
    ramp.paste(horizontal_gradient((40, h), [(0, (0, 0, 0)), (1, (255, 255, 255))]).convert("L"), (x0 - 40, 0))
    card = Image.composite(blurred, card, ramp)
    dr = ImageDraw.Draw(card)
    gem = boost_gem(70)
    cx = x0 + (w - x0) // 2
    card.alpha_composite(gem, (cx - gem.width // 2, 150))
    dr.text((cx, 300), "THIS CARD IS LOCKED", font=font("display_bold", 54), fill=FG, anchor="mm")
    f2 = font("sans", 32)
    dr.text((cx, 362), "Boost the server to unlock your laurel,", font=f2, fill=(220, 210, 232), anchor="mm")
    dr.text((cx, 404), "the Patron role and a card like this.", font=f2, fill=(220, 210, 232), anchor="mm")
    return card


def _boost_frame(size, avatar, name, boost_count, tier, booster_number, since, server_name, phase, frame_t,
                 locked, seed, with_grain):
    w, h = size
    card = Image.new("RGBA", size, (7, 7, 9, 255))
    card.alpha_composite(vertical_gradient(size, [(0, (14, 12, 18)), (1, (5, 5, 7))]).convert("RGBA"))
    drift = math.sin(frame_t * 2 * math.pi)
    card.alpha_composite(radial_glow(size, (420 + 30 * drift, 300), (560, 430), BOOST_VIOLET, 46))
    card.alpha_composite(radial_glow(size, (1240 - 40 * drift, 110), (520, 300), BOOST_PINK, 34))
    card.alpha_composite(radial_glow(size, (1100 + 30 * drift, 560), (560, 260), BOOST_CYAN, 18))
    card.alpha_composite(radial_glow(size, (330, 300), (300, 300), (255, 255, 255), 30))
    rnd = random.Random(seed)
    dust = Image.new("RGBA", size, (0, 0, 0, 0))
    dd = ImageDraw.Draw(dust)
    for _ in range(140):
        x, y = rnd.uniform(0, w), rnd.uniform(0, h)
        r = rnd.choice((0.8, 1.0, 1.3, 1.8))
        tw = 0.5 + 0.5 * math.sin(frame_t * 2 * math.pi + rnd.uniform(0, 6.28))
        dd.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, int(40 + 120 * tw * rnd.random())))
    card.alpha_composite(dust)
    tint = _iridescent_tint(size, frame_t)
    card.alpha_composite(computer_use_edge(size, (255, 255, 255), phase=phase, band=44, strength=2.2, fill_alpha=0.40,
                                           dot_alpha=1.0, dot_offset=(frame_t * 22, frame_t * 16), tint=tint))
    inner = edge_mask(size, phase=phase, band=44, strength=2.2, blur=2)
    inner_line = ImageChops.subtract(inner.filter(ImageFilter.MaxFilter(5)), inner)
    line_layer = tint.convert("RGBA")
    line_layer.putalpha(inner_line.point(lambda v: int(v * 0.9)))
    card.alpha_composite(line_layer)
    pill = notice_pill(f"{server_name} Assistant", "✦" if _font_has("mono", "✦") else "*", "boost detected", white=True)
    card.alpha_composite(pill, ((w - pill.width) // 2, 30))
    d = 270
    cx, cy = 330, 330
    wreath = laurel(d, seed=seed)
    card.alpha_composite(radial_glow(size, (cx, cy), (d * 0.85, d * 0.85), (255, 255, 255), 60))
    card.alpha_composite(wreath, (int(cx - wreath.width / 2), int(cy - wreath.height / 2)))
    halo = ring(d + 18, 4, (255, 255, 255), 255)
    card.alpha_composite(halo, (int(cx - halo.width / 2), int(cy - halo.height / 2)))
    card.alpha_composite(avatar, (int(cx - d / 2), int(cy - d / 2)))
    gem = boost_gem(84)
    card.alpha_composite(gem, (int(cx + d * 0.30 - gem.width / 2 + 20), int(cy + d * 0.30 - gem.height / 2 + 20)))
    for i, (sx, sy, ss) in enumerate([(cx - 175, cy - 150, 46), (cx + 168, cy - 170, 30), (cx - 190, cy + 120, 26),
                                      (1490, 380, 34), (980, 112, 24), (1500, 170, 22)]):
        k = 0.55 + 0.45 * math.sin(frame_t * 2 * math.pi * (1 + i % 2) + i)
        sp = sparkle(int(ss * (0.8 + 0.4 * k)), alpha=int(150 + 105 * k))
        card.alpha_composite(sp, (int(sx - sp.width / 2), int(sy - sp.height / 2)))
    dr = ImageDraw.Draw(card)
    tx = 600
    card.alpha_composite(boost_gem(26), (tx - 8, 132))
    draw_tracked(dr, (tx + 40, 138), "SERVER BOOST", font("mono", 24), (255, 205, 252), tracking=8)
    head = metallic_text("BOOSTED", font("display", 128), tracking=10)
    sweep_x = int((frame_t * 1.6 - 0.3) * head.width)
    band = Image.new("L", head.size, 0)
    ImageDraw.Draw(band).polygon([(sweep_x, 0), (sweep_x + 70, 0), (sweep_x + 10, head.height), (sweep_x - 60, head.height)],
                                 fill=170)
    band = ImageChops.multiply(band.filter(ImageFilter.GaussianBlur(12)), head.getchannel("A"))
    shine = Image.new("RGBA", head.size, (255, 255, 255, 0))
    shine.putalpha(band)
    head = Image.alpha_composite(head, shine)
    card.alpha_composite(head, (tx - 22, 150))
    text, f_name = fit_text(dr, name, "sans_semibold", 66, 38, w - tx - 120)
    dr.text((tx, 376), text, font=f_name, fill=FG, anchor="ls")
    dr.text((tx, 392), f"joins the pantheon of {server_name}", font=font("serif_italic", 40), fill=(222, 212, 236))
    f_chip = font("mono", 21)
    chips = []
    if booster_number:
        chips.append(f"PATRON #{booster_number}")
    chips.append(f"{boost_count} BOOSTS")
    chips.append(f"LEVEL {tier}")
    if since:
        chips.append(since.upper())
    x = tx
    for i, t in enumerate(chips):
        c = chip(t, f_chip, fg=(250, 236, 255) if i == 0 else (225, 225, 230),
                 bg=(255, 115, 250, 40) if i == 0 else (255, 255, 255, 16),
                 outline=(255, 160, 252, 150) if i == 0 else (255, 255, 255, 50), tracking=2.5)
        if x + c.width > w - 80:
            break
        card.alpha_composite(c, (x, 470))
        x += c.width + 14
    wm = wordmark(56, alpha=0.55)
    if wm:
        card.alpha_composite(wm, (w - wm.width - 96, h - wm.height - 84))
    if locked:
        card = _lock_overlay(card)
    if with_grain:
        card.alpha_composite(grain(size, 5))
    return _finish(card)


def render_boost_card(avatar_bytes, display_name, boost_count, tier, booster_number=None, since="",
                      server_name="Metis", animated=False, locked=False, seed=None, frames=16, gif_width=1000):
    """Returns (bytes, extension). Animated -> GIF, else PNG."""
    size = (W, H)
    name = clean_name(display_name)
    seed = seed if seed is not None else (sum(map(ord, name)) or 7)
    avatar = avatar_disc(avatar_bytes, 270, name)
    if not animated:
        img = _boost_frame(size, avatar, name, boost_count, tier, booster_number, since, server_name,
                           phase=1.3, frame_t=0.18, locked=locked, seed=seed, with_grain=True)
        return _png(img), "png"
    gh = int(H * gif_width / W)
    out = []
    for i in range(frames):
        t = i / frames
        img = _boost_frame(size, avatar, name, boost_count, tier, booster_number, since, server_name,
                           phase=t * 2 * math.pi, frame_t=t, locked=locked, seed=seed, with_grain=False)
        img = img.resize((gif_width, gh), Image.LANCZOS)
        alpha = img.getchannel("A")
        rgb = Image.new("RGB", img.size, (12, 12, 14))
        rgb.paste(img, (0, 0), alpha)
        p = rgb.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)
        p.paste(255, (0, 0), alpha.point(lambda v: 255 if v < 128 else 0))
        out.append(p)
    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:], duration=80, loop=0, transparency=255,
                disposal=2, optimize=False)
    return buf.getvalue(), "gif"


__all__ = ["render_welcome_card", "render_boost_card", "clean_name"]
