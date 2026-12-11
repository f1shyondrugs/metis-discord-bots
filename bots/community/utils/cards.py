"""Metis welcome + boost card renderer (Pillow).

Minimal cards: flat dark background, avatar with one thin ring, two lines of text
and a small wordmark. The only signature element is a subtle version of the Metis
Computer-Use overlay edge (blurred wavy inner boundary, translucent fill and a dot
grid inside the band). Welcome = Metis grey, boost = Discord boost pink.
Rendering is CPU bound - call via asyncio.to_thread.
"""
from __future__ import annotations

import io
import math
import os
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

try:
    from fontTools.ttLib import TTFont
except Exception:  # pragma: no cover
    TTFont = None  # type: ignore

ASSETS = Path(os.getenv("METIS_ASSETS_DIR") or Path(__file__).resolve().parents[3] / "assets")
FONTS = ASSETS / "fonts"
BRAND = ASSETS / "brand"

W, H = 1600, 600
CARD_RADIUS = 40

BG_WELCOME = (20, 20, 20)        # #141414
BG_BOOST = (18, 15, 19)          # #120F13
GREY = (212, 212, 212)           # #D4D4D4 Metis primary
LOCKED_EDGE = (138, 138, 138)
FG = (244, 244, 245)             # #F4F4F5
MUTED = (138, 138, 138)          # #8A8A8A
PINK = (255, 115, 250)           # #FF73FA Discord boost
PINK_DARK = (201, 75, 196)       # #C94BC4 subtle accents only

# Layout grid shared by both cards
AVATAR_D = 240
AVATAR_X = 140
RING_W = 3
RING_GAP = 10
TEXT_X = 460
TEXT_MAX_W = W - TEXT_X - 120
NAME_SIZE = 92            # Geist 750: cap height 66px, identical to the previous Geist Bold 92px
NAME_TRACKING_EM = -0.07  # same letter-spacing as the metis.f1shy312.com hero headline
META_SIZE = 32
LINE_GAP = 16  # name descender line -> second line cap top

# Computer-Use edge (subtle)
EDGE_BAND = 18.0
EDGE_BLUR = 5
EDGE_FILL = 0.22
EDGE_DOT_ALPHA = 0.7
DOT_CELL = 8
DOT_R = 1.2

# Boost background pattern ("Variant C - Metis pattern")
PATTERN_PITCH = 12.8      # 12.8px at 1600px = exactly 8px in the 1000px GIF (no moire)
PATTERN_DOT_R = 1.2
PATTERN_DOT_ALPHA = 0.19
PATTERN_FADE = (0.30, 1.0)  # dot grid invisible left of 30% width, full at the right edge
WATERMARK_ALPHA = 0.08
WATERMARK_ALPHA_GREY = 0.065  # grey reads brighter than pink on the dark base
WATERMARK_SCALE = 1.3     # M height relative to the card height

FONT_FILES = {
    "sans": "Geist-Regular.ttf",
    "sans_semibold": "Geist-SemiBold.ttf",
    "sans_bold": "Geist-Bold.ttf" if (FONTS / "Geist-Bold.ttf").exists() else "Geist-ExtraBold.ttf",
    # Hero headline font of the Metis website: Geist variable at wght 750 (static instance)
    "name": "Geist-Hero750.ttf" if (FONTS / "Geist-Hero750.ttf").exists() else "Geist-Bold.ttf",
    "sans_heavy": "Geist-ExtraBold.ttf",
    "mono": "GeistMono-Medium.ttf",
}
FALLBACKS = [
    FONTS / "DejaVuSans-Bold.ttf",
    FONTS / "DejaVuSans.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
]


# ------------------------------------------------------------------ fonts/text
def _font_path(key: str) -> Optional[Path]:
    name = FONT_FILES.get(key)
    if name and (FONTS / name).exists():
        return FONTS / name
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


def truncate_text(draw, text, fnt, max_w):
    """Fixed size; cut the text and append an ellipsis when it is wider than max_w."""
    if draw.textlength(text, font=fnt) <= max_w:
        return text
    t = text
    while t and draw.textlength(t.rstrip() + "…", font=fnt) > max_w:
        t = t[:-1]
    return (t.rstrip() + "…") if t.strip() else "…"


def draw_tracked(draw, xy, text, fnt, fill, tracking=0.0, anchor="ls"):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill, anchor=anchor)
        x += draw.textlength(ch, font=fnt) + tracking
    return x - tracking


def _is_hero_font(fnt) -> bool:
    return "Hero750" in str(getattr(fnt, "path", ""))


def name_tracking(fnt) -> float:
    """CSS-style letter-spacing in px; only for the Latin hero font (fallback scripts keep shaping)."""
    return NAME_TRACKING_EM * fnt.size if _is_hero_font(fnt) else 0.0


def tracked_length(draw, text, fnt, tracking) -> float:
    if not text:
        return 0.0
    return draw.textlength(text, font=fnt) + tracking * (len(text) - 1)


def truncate_tracked(draw, text, fnt, max_w, tracking):
    """Like truncate_text, but measures with letter-spacing."""
    if tracked_length(draw, text, fnt, tracking) <= max_w:
        return text
    t = text
    while t and tracked_length(draw, t.rstrip() + "…", fnt, tracking) > max_w:
        t = t[:-1]
    return (t.rstrip() + "…") if t.strip() else "…"


def draw_spaced(draw, xy, text, fnt, fill, tracking):
    """Letter-spaced text that keeps kerning: each glyph sits at advance(prefix) + i*tracking."""
    x, y = xy
    if not tracking:
        draw.text((x, y), text, font=fnt, fill=fill, anchor="ls")
        return
    for i, ch in enumerate(text):
        if not ch.isspace():
            draw.text((x + draw.textlength(text[:i], font=fnt) + i * tracking, y), ch,
                      font=fnt, fill=fill, anchor="ls")


def cap_height(fnt) -> int:
    l, t, r, b = fnt.getbbox("H", anchor="ls")
    return -t


def fmt_num(n) -> str:
    try:
        return f"{int(n):,}".replace(",", ".")
    except (TypeError, ValueError):
        return str(n)


# ------------------------------------------------------------------ shapes
def radial_glow(size, center, radii, color, alpha):
    g = Image.radial_gradient("L").resize((max(1, int(radii[0] * 2)), max(1, int(radii[1] * 2))))
    # radial_gradient is ~181 at the box edge; map 0..180 -> 1..0 so it fades out inside its box.
    g = g.point(lambda v: int(alpha * max(0.0, 1 - v / 180) ** 1.5))
    mask = Image.new("L", size, 0)
    mask.paste(g, (int(center[0] - radii[0]), int(center[1] - radii[1])))
    layer = Image.new("RGBA", size, tuple(color) + (0,))
    layer.putalpha(mask)
    return layer


@lru_cache(maxsize=4)
def rounded_mask(size, radius, scale=4):
    w, h = size
    m = Image.new("L", (w * scale, h * scale), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, w * scale - 1, h * scale - 1), radius * scale, fill=255)
    return m.resize(size, Image.LANCZOS)


def circle_mask(d, scale=4):
    m = Image.new("L", (d * scale, d * scale), 0)
    ImageDraw.Draw(m).ellipse((0, 0, d * scale - 1, d * scale - 1), fill=255)
    return m.resize((d, d), Image.LANCZOS)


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
        img = Image.new("RGBA", (d, d), (36, 36, 38, 255))
        ImageDraw.Draw(img).text((d / 2, d / 2), (fallback_letter or "M")[:1].upper(),
                                 font=font("sans_semibold", int(d * 0.4)), fill=(200, 200, 204), anchor="mm")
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


# ------------------------------------------------------------------ boost background pattern
def _smoothstep(e0, e1, x):
    t = min(1.0, max(0.0, (x - e0) / (e1 - e0)))
    return t * t * (3 - 2 * t)


@lru_cache(maxsize=4)
def metis_pattern(size, color):
    """Static 'Metis pattern': faint dot grid fading in toward the right + big cropped M watermark."""
    w, h = size
    s = 4
    dots = Image.new("L", (w * s, h * s), 0)
    dd = ImageDraw.Draw(dots)
    p, r = PATTERN_PITCH * s, PATTERN_DOT_R * s
    off = PATTERN_PITCH * s * 0.4375  # dot centres land on GIF pixel centres after the 0.625x resize
    yy = off
    while yy < h * s:
        xx = off
        while xx < w * s:
            dd.ellipse((xx - r, yy - r, xx + r, yy + r), fill=255)
            xx += p
        yy += p
    dots = dots.resize(size, Image.LANCZOS)
    e0, e1 = PATTERN_FADE
    ramp = Image.new("L", (w, 1))
    ramp.putdata([int(255 * PATTERN_DOT_ALPHA * _smoothstep(e0, e1, (x + 0.5) / w)) for x in range(w)])
    a = ImageChops.multiply(dots, ramp.resize(size))

    mp = BRAND / "metis-m-white.png"
    if mp.exists():
        m = Image.open(mp).convert("RGBA")
        bb = m.getchannel("A").getbbox()
        if bb:
            m = m.crop(bb)
        mh = int(h * WATERMARK_SCALE)
        m = m.getchannel("A").resize((int(m.width * mh / m.height), mh), Image.LANCZOS)
        wm_alpha = WATERMARK_ALPHA_GREY if color == tuple(GREY) else WATERMARK_ALPHA
        m = m.point(lambda v: int(v * wm_alpha))
        wm = Image.new("L", size, 0)
        # Bleeds off the top/right edge, right of the avatar/name start.
        wm.paste(m, (w - int(m.width * 0.78), -int(mh * 0.16)))
        a = ImageChops.add(a, ImageChops.multiply(wm, ImageChops.invert(a)))
    layer = Image.new("RGBA", size, tuple(color) + (0,))
    layer.putalpha(a)
    return layer


# ------------------------------------------------------------------ Computer-Use edge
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


def edge_mask(size, phase=0.0, band=EDGE_BAND, strength=1.0, radius=CARD_RADIUS, blur=EDGE_BLUR):
    """White = visible edge band: the overlay's wavy interior path (3*sin + 1.5*sin), blurred."""
    w, h = size
    samples = _rounded_rect_samples(0, 0, w, h, radius)
    waves = max(3, round(2 * (w + h) / 650))
    tau = 2 * math.pi
    poly = []
    for x, y, nx, ny, t in samples:
        # integer phase multipliers so a 0..2pi phase sweep loops seamlessly
        disp = 3 * math.sin(tau * waves * t - phase) + 1.5 * math.sin(tau * (waves + 3) * t + phase)
        d = band + disp * strength
        poly.append((x + nx * d, y + ny * d))
    m = Image.new("L", size, 255)
    ImageDraw.Draw(m).polygon(poly, fill=0)
    return m.filter(ImageFilter.GaussianBlur(blur))


@lru_cache(maxsize=4)
def _dot_sheet(size, cell, radius):
    """Alpha-only dot grid, one cell larger than size so it can be cropped at any offset."""
    w, h = size
    s = 8
    tile = Image.new("L", (cell * s, cell * s), 0)
    c = cell * s / 2
    ImageDraw.Draw(tile).ellipse((c - radius * s, c - radius * s, c + radius * s, c + radius * s), fill=255)
    tile = tile.resize((cell, cell), Image.LANCZOS)
    sheet = Image.new("L", (w + cell, h + cell), 0)
    for y in range(0, h + cell, cell):
        for x in range(0, w + cell, cell):
            sheet.paste(tile, (x, y))
    return sheet


def dot_field(size, cell=DOT_CELL, radius=DOT_R, offset=(0, 0)):
    w, h = size
    ox, oy = int(round(offset[0])) % cell, int(round(offset[1])) % cell
    return _dot_sheet(size, cell, radius).crop((cell - ox, cell - oy, cell - ox + w, cell - oy + h))


def computer_use_edge(size, color, phase=0.0, dot_offset=(0, 0), fill_alpha=EDGE_FILL, dot_alpha=EDGE_DOT_ALPHA):
    mask = edge_mask(size, phase=phase)
    layer = Image.new("RGBA", size, tuple(color) + (0,))
    # Bright at the rim, fading inward (gamma) plus a faint soft glow, so it reads as light, not a mat.
    fill_a = mask.point(lambda v: int(255 * fill_alpha * (v / 255) ** 1.8))
    glow_a = mask.filter(ImageFilter.GaussianBlur(14)).point(lambda v: int(v * 0.07))
    dots_a = ImageChops.multiply(dot_field(size, offset=dot_offset),
                                 mask.point(lambda v: int(255 * dot_alpha * (v / 255) ** 2.4)))
    a = ImageChops.add(fill_a, ImageChops.multiply(glow_a, ImageChops.invert(fill_a)))
    a = ImageChops.add(a, ImageChops.multiply(dots_a, ImageChops.invert(a)))
    layer.putalpha(a)
    return layer


# ------------------------------------------------------------------ layout
def _content_layer(avatar, ring_color, name, meta_runs, glow_color, glow_alpha=10):
    """Transparent layer with everything except background and edge (shared grid).

    meta_runs: list of (text, colour) drawn left to right on one baseline.
    """
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cy = H // 2
    acx = AVATAR_X + AVATAR_D // 2
    if glow_alpha:  # skipped for GIFs: a 10-alpha gradient bands after palette quantization
        layer.alpha_composite(radial_glow((W, H), (acx, cy), (300, 300), glow_color, glow_alpha))
    rd = AVATAR_D + 2 * (RING_GAP + RING_W)
    layer.alpha_composite(ring(rd, RING_W, ring_color), (acx - rd // 2, cy - rd // 2))
    layer.alpha_composite(avatar, (AVATAR_X, cy - AVATAR_D // 2))

    dr = ImageDraw.Draw(layer)
    f_name = font_for_text("name", NAME_SIZE, name)
    tracking = name_tracking(f_name)
    name_text = truncate_tracked(dr, name, f_name, TEXT_MAX_W, tracking)
    meta_text = "".join(t for t, _ in meta_runs)
    f_meta = font_for_text("sans", META_SIZE, meta_text)
    # Vertical metrics come from the fonts (cap height + descent), never from the
    # glyphs of this particular name, so names with/without descenders sit identically.
    _, d_name = f_name.getmetrics()
    _, d_meta = f_meta.getmetrics()
    cn, cm = cap_height(f_name), cap_height(f_meta)
    total = cn + d_name + LINE_GAP + cm + d_meta
    top = cy - total / 2
    b_name = round(top + cn)
    b_meta = round(b_name + d_name + LINE_GAP + cm)
    draw_spaced(dr, (TEXT_X - 3, b_name), name_text, f_name, FG, tracking)
    x = TEXT_X
    for text, color in meta_runs:
        dr.text((x, b_meta), text, font=f_meta, fill=color, anchor="ls")
        x += dr.textlength(text, font=f_meta)

    wm = wordmark(38, alpha=0.35)
    if wm:
        layer.alpha_composite(wm, (W - wm.width - 64, H - wm.height - 56))
    return layer


def _compose(bg, edge_color, content, phase, dot_offset=(0, 0), pattern=None):
    card = Image.new("RGBA", (W, H), bg + (255,))
    if pattern is not None:
        card.alpha_composite(metis_pattern((W, H), tuple(pattern)))
    card.alpha_composite(computer_use_edge((W, H), edge_color, phase=phase, dot_offset=dot_offset))
    card.alpha_composite(content)
    card.putalpha(rounded_mask((W, H), CARD_RADIUS))
    return card


def _png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def _encode_gif(content, bg, edge_color, pattern, frames, gif_width):
    """Animated GIF where only the edge (and dot grid) moves."""
    frames = max(2, int(frames))
    gh = int(H * gif_width / W)
    rgba_frames = []
    for i in range(frames):
        t = i / frames
        img = _compose(bg, edge_color, content, phase=t * 2 * math.pi,
                       dot_offset=(t * DOT_CELL, t * DOT_CELL), pattern=pattern)
        rgba_frames.append(img.resize((gif_width, gh), Image.LANCZOS))
    alpha = rgba_frames[0].getchannel("A")
    hole = alpha.point(lambda v: 255 if v < 128 else 0)

    def flat(img):
        rgb = Image.new("RGB", img.size, bg)
        rgb.paste(img, (0, 0), img.getchannel("A"))
        return rgb

    flats = [flat(f) for f in rgba_frames]
    # One shared palette from a few frames stacked; 255 colours + index 255 for transparency.
    sample = Image.new("RGB", (gif_width, gh * 3))
    for k, idx in enumerate((0, frames // 3, 2 * frames // 3)):
        sample.paste(flats[idx], (0, gh * k))
    pal = sample.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    out = []
    for rgb in flats:
        p = rgb.quantize(palette=pal, dither=Image.Dither.NONE)
        p.paste(255, (0, 0), hole)
        out.append(p)
    buf = io.BytesIO()
    out[0].save(buf, format="GIF", save_all=True, append_images=out[1:], duration=70, loop=0,
                transparency=255, disposal=1, optimize=False)
    return buf.getvalue()


# ------------------------------------------------------------------ public API
def render_welcome_card(avatar_bytes, display_name, member_number, inviter_name=None, server_name="Metis") -> bytes:
    """``inviter_name`` and ``server_name`` are accepted for API compatibility; the card does not show them."""
    name = clean_name(display_name)
    content = _content_layer(
        avatar_disc(avatar_bytes, AVATAR_D, name), GREY, name,
        [(f"Member #{fmt_num(member_number)}", MUTED)], (255, 255, 255),
    )
    return _png(_compose(BG_WELCOME, GREY, content, phase=0.9))


def render_welcome_gif(avatar_bytes, display_name, member_number, frames=20, gif_width=1000) -> bytes:
    """Animated join card (GIF): same design as the PNG, only the edge moves."""
    name = clean_name(display_name)
    content = _content_layer(
        avatar_disc(avatar_bytes, AVATAR_D, name), GREY, name,
        [(f"Member #{fmt_num(member_number)}", MUTED)], (255, 255, 255), glow_alpha=0,
    )
    return _encode_gif(content, BG_WELCOME, GREY, None, max(2, int(frames)), gif_width)


def render_boost_card(avatar_bytes, display_name, boost_count, tier, booster_number=None, since="",
                      server_name="Metis", animated=False, locked=False, seed=None, frames=20, gif_width=1000):
    """Returns (bytes, extension). Animated -> GIF (only the edge moves), else PNG.

    ``boost_count``, ``tier``, ``since``, ``server_name`` and ``seed`` are accepted for API
    compatibility; the minimal design does not show them.
    """
    name = clean_name(display_name)
    if locked:
        runs = [("Boost", PINK), (" to unlock your card", MUTED)]
        edge_color, ring_color, glow, pattern = LOCKED_EDGE, GREY, (255, 255, 255), GREY
    else:
        if booster_number:
            runs = [("You\u2019re ", MUTED), (f"Booster #{fmt_num(booster_number)}", PINK)]
        else:
            runs = [("You\u2019re a ", MUTED), ("Booster", PINK)]
        edge_color, ring_color, glow, pattern = PINK, PINK, PINK, PINK
    content = _content_layer(avatar_disc(avatar_bytes, AVATAR_D, name), ring_color, name, runs, glow,
                             glow_alpha=0 if animated else 10)

    if not animated:
        return _png(_compose(BG_BOOST, edge_color, content, phase=1.3, pattern=pattern)), "png"

    return _encode_gif(content, BG_BOOST, edge_color, pattern, frames, gif_width), "gif"


__all__ = ["render_welcome_card", "render_welcome_gif", "render_boost_card", "clean_name"]
