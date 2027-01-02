"""ScoreDesk Luminous Soft-Flat Design System + PIL Vector Graphics Engine.

Generates crisp supersampled icons, soft pastel aurora backgrounds, a maimai-inspired
circular score ring gauge, and judgment distribution bars purely offline via Pillow.
"""
from collections import OrderedDict
import math
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ── Palette: Airy Periwinkle Mist & Soft Daylight Flat ────────────────────────
BG = '#EEF1FB'              # Soft lavender-mist canvas
RAIL = '#F7F9FF'            # Light frosted navigation rail
SURFACE = '#FFFFFF'         # Pure floating card surface
SURFACE_TINT = '#F4F6FD'    # Subtle inner panel tint
INPUT_BG = '#EFF2FA'        # Borderless soft-filled input surface
INPUT_FOCUS = '#E6EBFA'     # Gentle highlight on input focus

BORDER = '#E3E8F6'          # Ultra-soft cool hairline
BORDER_STRONG = '#CFD7EE'

INK = '#1E2438'             # Deep soft charcoal-indigo
INK_SOFT = '#475069'
MUTED = '#7E88A3'

# Brand Periwinkle-Indigo (inspired by modern soft-flat apps, distinctly tuned for ScoreDesk)
ACCENT = '#5468D4'
ACCENT_HOVER = '#4557C2'
ACCENT_SOFT = '#E6EAFF'
ACCENT_TINT = '#F0F3FF'

SUCCESS = '#12A17E'
SUCCESS_SOFT = '#E3F8F1'

WARNING = '#D9821E'
WARNING_SOFT = '#FEF5E6'

DANGER = '#E24C6B'
DANGER_SOFT = '#FDECEF'

# Maimai Difficulty Palette: (solid, hover, pastel_wash, deep_text)
DIFF_PALETTE = {
    'BASIC':     ('#27B368', '#1E9A57', '#E8F8EF', '#167943'),
    'ADVANCED':  ('#E89A1C', '#CF8612', '#FEF5E4', '#A66308'),
    'EXPERT':    ('#E5536D', '#CE3E58', '#FDECEF', '#B32842'),
    'MASTER':    ('#8C52E5', '#763BD2', '#F2ECFE', '#632CB8'),
    'Re:MASTER': ('#B57CF2', '#9F62E3', '#F6F0FE', '#7C3FC7'),
}
DIFF_COLORS = {k: (v[0], v[1]) for k, v in DIFF_PALETTE.items()}

JUDGE_COLORS = {
    'CP': '#F0A824',
    'PERFECT': '#F27D3B',
    'GREAT': '#E55E97',
    'GOOD': '#18B088',
    'MISS': '#9BA5BE',
}

FONT_FAMILY = 'Microsoft YaHei UI'
MONO_FAMILY = 'Consolas'

_ICON_CACHE = {}
_BG_CACHE = OrderedDict()
_RING_CACHE = OrderedDict()
_BAR_CACHE = OrderedDict()
_FONT_PATH_CACHE = {}


def _lru_get(cache, key):
    value = cache.get(key)
    if value is not None:
        cache.move_to_end(key)
    return value


def _lru_put(cache, key, value, maxsize):
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > maxsize:
        cache.popitem(last=False)
    return value


def font(size=13, bold=False, mono=False):
    return (MONO_FAMILY if mono else FONT_FAMILY, size, 'bold' if bold else 'normal')


def _pil_font(size, bold=False):
    key = (size, bold)
    if key in _FONT_PATH_CACHE:
        return _FONT_PATH_CACHE[key]
    candidates = (
        ['C:/Windows/Fonts/msyhbd.ttc', 'C:/Windows/Fonts/segoeuib.ttf', 'C:/Windows/Fonts/arialbd.ttf']
        if bold else
        ['C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/segoeui.ttf', 'C:/Windows/Fonts/arial.ttf']
    )
    loaded = None
    for p in candidates:
        try:
            loaded = ImageFont.truetype(p, size)
            break
        except OSError:
            continue
    loaded = loaded or ImageFont.load_default()
    _FONT_PATH_CACHE[key] = loaded
    return loaded


def _hex_rgb(code):
    code = code.lstrip('#')
    return tuple(int(code[i:i + 2], 16) for i in (0, 2, 4))


def _lerp_color(c1, c2, t):
    r1, g1, b1 = _hex_rgb(c1)
    r2, g2, b2 = _hex_rgb(c2)
    return (
        int(r1 + (r2 - r1) * t),
        int(g1 + (g2 - g1) * t),
        int(b1 + (b2 - b1) * t),
    )


# ── Soft Pastel Aurora Gradient Backdrop ──────────────────────────────────────

def header_banner_image(title, subtitle, width=1600, height=76):
    """Seamless full-bleed pastel aurora ribbon with true alpha-blended 2x typography."""
    key = ('hdr_banner', title, subtitle, width, height)
    cached = _lru_get(_BG_CACHE, key)
    if cached is not None:
        return cached
    # 1. Base pastel aurora gradient (cached separately by dimensions)
    bg_key = ('hdr_base_pil', width, height)
    base = _lru_get(_BG_CACHE, bg_key)
    if base is None:
        sw, sh = max(64, width // 4), max(16, height // 2)
        img = Image.new('RGB', (sw, sh))
        px = img.load()
        top_l = _hex_rgb('#DDE5FF')
        top_m = _hex_rgb('#E7E2FF')
        top_r = _hex_rgb('#DBF0FA')
        bot = _hex_rgb(BG)
        for y in range(sh):
            ty = (y / max(1, sh - 1)) ** 1.15
            for x in range(sw):
                tx = x / max(1, sw - 1)
                if tx < 0.5:
                    u = tx * 2
                    tr = top_l[0] * (1 - u) + top_m[0] * u
                    tg = top_l[1] * (1 - u) + top_m[1] * u
                    tb = top_l[2] * (1 - u) + top_m[2] * u
                else:
                    u = (tx - 0.5) * 2
                    tr = top_m[0] * (1 - u) + top_r[0] * u
                    tg = top_m[1] * (1 - u) + top_r[1] * u
                    tb = top_m[2] * (1 - u) + top_r[2] * u
                px[x, y] = (
                    int(tr * (1 - ty) + bot[0] * ty),
                    int(tg * (1 - ty) + bot[1] * ty),
                    int(tb * (1 - ty) + bot[2] * ty),
                )
        base = img.resize((width * 2, height * 2), Image.Resampling.BICUBIC).convert('RGBA')
        _lru_put(_BG_CACHE, bg_key, base, 24)

    # 2. Composite crisp 2x supersampled title + subtitle directly over gradient (zero box seam!)
    canvas = base.copy()
    d = ImageDraw.Draw(canvas)
    f_title = _pil_font(44, bold=True)
    f_sub = _pil_font(22, bold=False)
    d.text((48, 20), title, font=f_title, fill=_hex_rgb(INK) + (255,))
    d.text((50, 82), subtitle, font=f_sub, fill=_hex_rgb(MUTED) + (255,))
    final = canvas.convert('RGB').resize((width, height), Image.Resampling.LANCZOS)
    ctk_img = ctk.CTkImage(light_image=final, size=(width, height))
    return _lru_put(_BG_CACHE, key, ctk_img, 24)


def header_gradient_image(width=1440, height=84):
    """Seamless top pastel aurora ribbon that fades smoothly into BG (#EEF1FB) at bottom."""
    key = ('hdr_grad', width, height)
    cached = _lru_get(_BG_CACHE, key)
    if cached is not None:
        return cached
    sw, sh = max(64, width // 4), max(16, height // 2)
    img = Image.new('RGB', (sw, sh))
    px = img.load()
    top_l = _hex_rgb('#DEE6FE')
    top_m = _hex_rgb('#E6E6FE')
    top_r = _hex_rgb('#DDF0FA')
    bot = _hex_rgb(BG)
    for y in range(sh):
        ty = (y / max(1, sh - 1)) ** 1.15
        for x in range(sw):
            tx = x / max(1, sw - 1)
            if tx < 0.5:
                u = tx * 2
                tr = top_l[0] * (1 - u) + top_m[0] * u
                tg = top_l[1] * (1 - u) + top_m[1] * u
                tb = top_l[2] * (1 - u) + top_m[2] * u
            else:
                u = (tx - 0.5) * 2
                tr = top_m[0] * (1 - u) + top_r[0] * u
                tg = top_m[1] * (1 - u) + top_r[1] * u
                tb = top_m[2] * (1 - u) + top_r[2] * u
            px[x, y] = (
                int(tr * (1 - ty) + bot[0] * ty),
                int(tg * (1 - ty) + bot[1] * ty),
                int(tb * (1 - ty) + bot[2] * ty),
            )
    final = img.resize((width, height), Image.Resampling.BICUBIC)
    ctk_img = ctk.CTkImage(light_image=final, size=(width, height))
    return _lru_put(_BG_CACHE, key, ctk_img, 24)


def aurora_image(width=1440, height=920):
    """Cached soft diagonal periwinkle-lavender-sky gradient with subtle glow blooms."""
    key = (width, height)
    cached = _lru_get(_BG_CACHE, key)
    if cached is not None:
        return cached
    # Render at 1/4 resolution then smoothly upscale — silky smooth and <15ms!
    sw, sh = max(64, width // 4), max(64, height // 4)
    base = Image.new('RGB', (sw, sh))
    px = base.load()
    c_tl = _hex_rgb('#E9EEFE')
    c_tr = _hex_rgb('#E3E9FD')
    c_bl = _hex_rgb('#F5F6FC')
    c_br = _hex_rgb('#E7F3FC')
    for y in range(sh):
        ty = y / max(1, sh - 1)
        for x in range(sw):
            tx = x / max(1, sw - 1)
            r = int((c_tl[0] * (1 - tx) + c_tr[0] * tx) * (1 - ty) + (c_bl[0] * (1 - tx) + c_br[0] * tx) * ty)
            g = int((c_tl[1] * (1 - tx) + c_tr[1] * tx) * (1 - ty) + (c_bl[1] * (1 - tx) + c_br[1] * tx) * ty)
            b = int((c_tl[2] * (1 - tx) + c_tr[2] * tx) * (1 - ty) + (c_bl[2] * (1 - tx) + c_br[2] * tx) * ty)
            px[x, y] = (r, g, b)

    # Soft radial pastel blooms (lavender top-right + mint-sky bottom-right)
    overlay = Image.new('RGBA', (sw, sh), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.ellipse((int(sw * 0.55), -int(sh * 0.2), int(sw * 1.15), int(sh * 0.55)), fill=(166, 178, 250, 52))
    od.ellipse((int(sw * 0.45), int(sh * 0.55), int(sw * 1.1), int(sh * 1.25)), fill=(158, 224, 232, 42))
    od.ellipse((-int(sw * 0.15), int(sh * 0.45), int(sw * 0.45), int(sh * 1.15)), fill=(214, 198, 252, 36))
    overlay = overlay.filter(ImageFilter.GaussianBlur(radius=max(12, sw // 10)))

    merged = Image.alpha_composite(base.convert('RGBA'), overlay).convert('RGB')
    final = merged.resize((width, height), Image.Resampling.BICUBIC)
    ctk_img = ctk.CTkImage(light_image=final, size=(width, height))
    return _lru_put(_BG_CACHE, key, ctk_img, 24)


# ── Supersampled Antialiased Vector Icons ─────────────────────────────────────

def brand_logo(size=40):
    """Layered translucent double-squircle ScoreDesk emblem (maimai ring motif)."""
    key = ('brand_logo', size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    s = size * 4
    img = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # Back translucent offset squircle
    d.rounded_rectangle((int(s * 0.22), int(s * 0.22), int(s * 0.94), int(s * 0.94)), radius=int(s * 0.24), fill=(134, 152, 238, 120))
    # Front crisp indigo squircle
    d.rounded_rectangle((int(s * 0.06), int(s * 0.08), int(s * 0.78), int(s * 0.80)), radius=int(s * 0.24), fill=_hex_rgb(ACCENT) + (255,))
    # Crisp white maimai-inspired open ring + beat dot inside
    pad = int(s * 0.20)
    box = (int(s * 0.06) + pad, int(s * 0.08) + pad, int(s * 0.78) - pad, int(s * 0.80) - pad)
    d.arc(box, start=35, end=325, fill=(255, 255, 255, 255), width=max(4, int(s * 0.075)))
    cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    r = max(3, int(s * 0.06))
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(195, 240, 232, 255))
    out = img.resize((size, size), Image.Resampling.LANCZOS)
    ctk_img = ctk.CTkImage(light_image=out, size=(size, size))
    _ICON_CACHE[key] = ctk_img
    return ctk_img


def ticket_hero_icon(size=46):
    """Layered soft-flat ticket icon for the Account Tool header."""
    key = ('ticket_hero', size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    s = size * 4
    img = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((int(s * 0.16), int(s * 0.20), int(s * 0.94), int(s * 0.86)), radius=int(s * 0.22), fill=(140, 158, 242, 115))
    d.rounded_rectangle((int(s * 0.06), int(s * 0.14), int(s * 0.84), int(s * 0.78)), radius=int(s * 0.22), fill=_hex_rgb(ACCENT) + (255,))
    # Ticket perforation notches & star line
    nr = int(s * 0.085)
    d.ellipse((int(s * 0.06) - nr, int(s * 0.46) - nr, int(s * 0.06) + nr, int(s * 0.46) + nr), fill=(255, 255, 255, 220))
    d.ellipse((int(s * 0.84) - nr, int(s * 0.46) - nr, int(s * 0.84) + nr, int(s * 0.46) + nr), fill=(255, 255, 255, 220))
    w = max(4, int(s * 0.055))
    d.rounded_rectangle((int(s * 0.24), int(s * 0.34), int(s * 0.66), int(s * 0.42)), radius=w, fill=(255, 255, 255, 245))
    d.rounded_rectangle((int(s * 0.24), int(s * 0.50), int(s * 0.50), int(s * 0.57)), radius=w, fill=(205, 232, 255, 230))
    out = img.resize((size, size), Image.Resampling.LANCZOS)
    ctk_img = ctk.CTkImage(light_image=out, size=(size, size))
    _ICON_CACHE[key] = ctk_img
    return ctk_img


def icon(name, color=INK_SOFT, size=18):
    """Crisp 4x supersampled minimal line icon."""
    key = (name, color, size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    s = size * 4
    img = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    col = _hex_rgb(color) + (255,)
    w = max(4, int(s * 0.095))
    p = int(s * 0.16)
    q = s - p
    mid = s // 2

    if name == 'work':
        # Playful disc / score deck gauge
        d.ellipse((p, p, q, q), outline=col, width=w)
        d.arc((p + int(s * 0.15), p + int(s * 0.15), q - int(s * 0.15), q - int(s * 0.15)), 210, 35, fill=col, width=w)
        r = max(3, int(s * 0.07))
        d.ellipse((mid - r, mid - r, mid + r, mid + r), fill=col)
    elif name == 'library':
        # Musical note / catalog
        d.line([(int(s * 0.42), int(s * 0.22)), (int(s * 0.78), int(s * 0.16))], fill=col, width=w)
        d.line([(int(s * 0.42), int(s * 0.22)), (int(s * 0.42), int(s * 0.72))], fill=col, width=w)
        d.line([(int(s * 0.78), int(s * 0.16)), (int(s * 0.78), int(s * 0.64))], fill=col, width=w)
        r = int(s * 0.11)
        d.ellipse((int(s * 0.42) - r * 2, int(s * 0.72) - r, int(s * 0.42), int(s * 0.72) + r), fill=col)
        d.ellipse((int(s * 0.78) - r * 2, int(s * 0.64) - r, int(s * 0.78), int(s * 0.64) + r), fill=col)
    elif name == 'account':
        # Gift / item box icon
        d.rounded_rectangle((p, int(s * 0.26), q, int(s * 0.74)), radius=int(s * 0.12), outline=col, width=w)
        d.line([(int(s * 0.42), int(s * 0.28)), (int(s * 0.42), int(s * 0.72))], fill=col, width=max(3, w - 1))
        r = max(3, int(s * 0.055))
        d.ellipse((int(s * 0.62) - r, mid - r, int(s * 0.62) + r, mid + r), fill=col)
    elif name == 'unlock':
        # Open padlock icon for Song Unlock page
        d.arc((int(s * 0.30), int(s * 0.14), int(s * 0.70), int(s * 0.54)), start=195, end=355, fill=col, width=w)
        d.line([(int(s * 0.30), int(s * 0.34)), (int(s * 0.30), int(s * 0.48))], fill=col, width=w)
        d.rounded_rectangle((int(s * 0.22), int(s * 0.46), int(s * 0.78), int(s * 0.84)), radius=int(s * 0.11), outline=col, width=w)
        r = max(3, int(s * 0.06))
        d.ellipse((mid - r, int(s * 0.64) - r, mid + r, int(s * 0.64) + r), fill=col)
    elif name == 'archive':
        # Stacked archive layers
        d.rounded_rectangle((p, int(s * 0.18), q, int(s * 0.44)), radius=int(s * 0.09), outline=col, width=w)
        d.rounded_rectangle((int(s * 0.22), int(s * 0.44), int(s * 0.78), int(s * 0.82)), radius=int(s * 0.09), outline=col, width=w)
        d.line([(int(s * 0.40), int(s * 0.60)), (int(s * 0.60), int(s * 0.60))], fill=col, width=w)
    elif name == 'history':
        # Clock
        d.ellipse((p, p, q, q), outline=col, width=w)
        d.line([(mid, int(s * 0.30)), (mid, mid), (int(s * 0.66), int(s * 0.58))], fill=col, width=w)
    elif name == 'settings':
        # Gear / sliders
        for y_f, dot_x in ((0.30, 0.38), (0.52, 0.66), (0.74, 0.44)):
            yy = int(s * y_f)
            d.line([(p, yy), (q, yy)], fill=col, width=max(3, w - 1))
            r = int(s * 0.085)
            xx = int(s * dot_x)
            d.ellipse((xx - r, yy - r, xx + r, yy + r), fill=col)
    elif name == 'help':
        # Book / info circle
        d.ellipse((p, p, q, q), outline=col, width=w)
        r = max(3, int(s * 0.055))
        d.ellipse((mid - r, int(s * 0.31) - r, mid + r, int(s * 0.31) + r), fill=col)
        d.line([(mid, int(s * 0.46)), (mid, int(s * 0.70))], fill=col, width=w)
    elif name == 'search':
        d.ellipse((p, p, int(s * 0.68), int(s * 0.68)), outline=col, width=w)
        d.line([(int(s * 0.62), int(s * 0.62)), (q, q)], fill=col, width=w)
    elif name == 'camera':
        # Image scan / OCR
        d.rounded_rectangle((p, int(s * 0.24), q, int(s * 0.78)), radius=int(s * 0.14), outline=col, width=w)
        r = int(s * 0.12)
        d.ellipse((mid - r, int(s * 0.52) - r, mid + r, int(s * 0.52) + r), outline=col, width=w)
    elif name == 'save':
        d.rounded_rectangle((int(s * 0.22), p, int(s * 0.78), q), radius=int(s * 0.10), outline=col, width=w)
        d.line([(int(s * 0.36), int(s * 0.38)), (int(s * 0.64), int(s * 0.38))], fill=col, width=w)
        d.line([(int(s * 0.36), int(s * 0.58)), (int(s * 0.64), int(s * 0.58))], fill=col, width=w)
    elif name == 'arrow':
        d.line([(int(s * 0.22), mid), (int(s * 0.74), mid)], fill=col, width=w)
        d.line([(int(s * 0.54), int(s * 0.30)), (int(s * 0.76), mid), (int(s * 0.54), int(s * 0.70))], fill=col, width=w)
    elif name == 'trash':
        d.line([(p, int(s * 0.28)), (q, int(s * 0.28))], fill=col, width=w)
        d.rounded_rectangle((int(s * 0.26), int(s * 0.28), int(s * 0.74), q), radius=int(s * 0.08), outline=col, width=w)
        d.line([(int(s * 0.40), int(s * 0.18)), (int(s * 0.60), int(s * 0.18))], fill=col, width=w)
    elif name == 'check':
        d.line([(int(s * 0.20), int(s * 0.52)), (int(s * 0.42), int(s * 0.74)), (int(s * 0.80), int(s * 0.28))], fill=col, width=w)
    else:
        d.ellipse((p, p, q, q), fill=col)

    out = img.resize((size, size), Image.Resampling.LANCZOS)
    ctk_img = ctk.CTkImage(light_image=out, size=(size, size))
    _ICON_CACHE[key] = ctk_img
    return ctk_img


# ── Maimai-Inspired Circular Score Ring Gauge ─────────────────────────────────

def score_ring_image(achievement=None, rank='—', combo_text='', diff_name='EXPERT', size=196):
    """Render an antialiased circular arcade ring gauge with gradient arc & center readout."""
    key = (f'{float(achievement):.4f}' if achievement is not None else None, rank, combo_text, diff_name, size)
    cached = _lru_get(_RING_CACHE, key)
    if cached is not None:
        return cached
    s = size * 2
    img = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = s // 2, s // 2

    # Soft outer halo circle
    outer_pad = int(s * 0.05)
    d.ellipse((outer_pad, outer_pad, s - outer_pad, s - outer_pad), fill=(247, 249, 255, 255), outline=(228, 234, 250, 255), width=3)

    # Track ring
    ring_pad = int(s * 0.12)
    ring_w = int(s * 0.075)
    box = (ring_pad, ring_pad, s - ring_pad, s - ring_pad)
    d.arc(box, start=0, end=360, fill=(231, 236, 251, 255), width=ring_w)

    # Choose gradient endpoints based on achievement / difficulty
    if achievement is not None:
        val = float(achievement)
        frac = max(0.0, min(1.0, val / 101.0))
        if val >= 100.5:
            c_start, c_end = '#6B7BF7', '#F2A922'  # SSS+ luminous indigo -> gold
        elif val >= 100.0:
            c_start, c_end = '#5468D4', '#A06CE8'  # SSS indigo -> violet
        elif val >= 97.0:
            c_start, c_end = '#4C7AE8', '#22B8A6'  # S..SS+ azure -> teal
        elif val >= 80.0:
            c_start, c_end = '#27B368', '#52C4B8'  # Clear emerald
        else:
            c_start, c_end = '#E5536D', '#F28B50'  # Below clear rose
        sweep = int(round(360 * frac))
        if sweep > 0:
            steps = max(12, sweep // 4)
            for i in range(steps):
                a0 = -90 + (sweep * i) / steps
                a1 = -90 + (sweep * (i + 1)) / steps + 1.2
                col = _lerp_color(c_start, c_end, i / max(1, steps - 1)) + (255,)
                d.arc(box, start=a0, end=a1, fill=col, width=ring_w)
            # Rounded cap dot at arc end
            ang = math.radians(-90 + sweep)
            r_mid = (s - 2 * ring_pad - ring_w) / 2
            ex = cx + r_mid * math.cos(ang)
            ey = cy + r_mid * math.sin(ang)
            cr = ring_w / 2
            d.ellipse((ex - cr, ey - cr, ex + cr, ey + cr), fill=_hex_rgb(c_end) + (255,))
            # Start cap dot
            sx = cx
            sy = cy - r_mid
            d.ellipse((sx - cr, sy - cr, sx + cr, sy + cr), fill=_hex_rgb(c_start) + (255,))

    # Inner clean white disc
    in_pad = ring_pad + ring_w + int(s * 0.03)
    d.ellipse((in_pad, in_pad, s - in_pad, s - in_pad), fill=(255, 255, 255, 255))

    # Center text: Rank pill + Achievement + Combo
    rank_col = _hex_rgb(ACCENT) if rank != '—' else _hex_rgb(MUTED)
    f_rank = _pil_font(int(s * 0.105), bold=True)
    f_ach = _pil_font(int(s * 0.112), bold=True)
    f_sub = _pil_font(int(s * 0.064), bold=True)

    ach_str = f'{float(achievement):.4f}%' if achievement is not None else '— %'
    rank_str = rank if rank != '—' else 'WAIT'
    sub_str = combo_text if combo_text and combo_text != '待录完判定' else diff_name

    # Draw rank label above achievement
    rb = d.textbbox((0, 0), rank_str, font=f_rank)
    rw, rh = rb[2] - rb[0], rb[3] - rb[1]
    d.text((cx - rw / 2, cy - int(s * 0.20) - rh / 2), rank_str, font=f_rank, fill=rank_col + (255,))

    ab = d.textbbox((0, 0), ach_str, font=f_ach)
    aw, ah = ab[2] - ab[0], ab[3] - ab[1]
    d.text((cx - aw / 2, cy - ah / 2 - int(s * 0.01)), ach_str, font=f_ach, fill=_hex_rgb(INK) + (255,))

    # Subtle pill badge for combo or difficulty below
    sb = d.textbbox((0, 0), sub_str, font=f_sub)
    sw, sh = sb[2] - sb[0], sb[3] - sb[1]
    px, py = int(s * 0.055), int(s * 0.025)
    pill_y = cy + int(s * 0.145)
    d.rounded_rectangle(
        (cx - sw / 2 - px, pill_y - sh / 2 - py, cx + sw / 2 + px, pill_y + sh / 2 + py),
        radius=int(s * 0.08),
        fill=_hex_rgb(ACCENT_SOFT) + (255,),
    )
    d.text((cx - sw / 2, pill_y - sh / 2 - 2), sub_str, font=f_sub, fill=_hex_rgb(ACCENT) + (255,))

    out = img.resize((size, size), Image.Resampling.LANCZOS)
    return _lru_put(_RING_CACHE, key, ctk.CTkImage(light_image=out, size=(size, size)), 32)


# ── Horizontal Judgment Distribution Pill Bar ─────────────────────────────────

def judge_bar_image(counts, width=540, height=10):
    """Render a smooth full-pill stacked judgment bar (CP/PERF/GREAT/GOOD/MISS)."""
    key = (tuple(counts) if counts else (), width, height)
    cached = _lru_get(_BAR_CACHE, key)
    if cached is not None:
        return cached
    s = 2
    w, h = width * s, height * s
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = h // 2
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=(232, 236, 249, 255))
    total = sum(counts) if counts else 0
    if total > 0:
        bar = Image.new('RGBA', (w, h), (0, 0, 0, 0))
        bd = ImageDraw.Draw(bar)
        colors = [JUDGE_COLORS['CP'], JUDGE_COLORS['PERFECT'], JUDGE_COLORS['GREAT'], JUDGE_COLORS['GOOD'], JUDGE_COLORS['MISS']]
        x = 0
        for idx, (val, col) in enumerate(zip(counts, colors)):
            if val <= 0:
                continue
            seg_w = w - x if idx == 4 or sum(counts[idx + 1:]) == 0 else max(4, round(w * val / total))
            bd.rectangle((x, 0, min(w, x + seg_w), h), fill=_hex_rgb(col) + (255,))
            x += seg_w
        mask = Image.new('L', (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=r, fill=255)
        img.paste(bar, (0, 0), mask)
    out = img.resize((width, height), Image.Resampling.LANCZOS)
    return _lru_put(_BAR_CACHE, key, ctk.CTkImage(light_image=out, size=(width, height)), 64)


# ── Soft-Flat Reusable Widget Factories ───────────────────────────────────────

def label(parent, text='', size=13, bold=False, color=INK, mono=False, **kw):
    return ctk.CTkLabel(parent, text=text, font=font(size, bold, mono), text_color=color, **kw)


def pill(parent, text='', color=ACCENT, bg=ACCENT_SOFT, size=11, bold=True, **kw):
    kw.setdefault('corner_radius', 14)
    kw.setdefault('height', 28)
    return ctk.CTkLabel(
        parent,
        text=f'  {text}  ' if text else '',
        font=font(size, bold),
        text_color=color,
        fg_color=bg,
        **kw,
    )


def card(parent, radius=20, border=True, fg=SURFACE, border_color=BORDER, **kw):
    return ctk.CTkFrame(
        parent,
        fg_color=fg,
        corner_radius=radius,
        border_width=1 if border else 0,
        border_color=border_color,
        **kw,
    )


def soft_panel(parent, radius=16, fg=SURFACE_TINT, **kw):
    return ctk.CTkFrame(parent, fg_color=fg, corner_radius=radius, border_width=0, **kw)


def scroll_frame(parent, **kw):
    kw.setdefault('fg_color', 'transparent')
    kw.setdefault('scrollbar_button_color', '#CDD6EF')
    kw.setdefault('scrollbar_button_hover_color', '#A6B5E3')
    return ctk.CTkScrollableFrame(parent, **kw)


def button(parent, text, command, variant='secondary', size=12, height=38, icon_name=None, **kw):
    styles = {
        'primary': (ACCENT, ACCENT_HOVER, SURFACE, 0, ACCENT),
        'soft': (ACCENT_SOFT, '#D8E0FF', ACCENT, 0, ACCENT_SOFT),
        'secondary': (SURFACE, '#F3F6FE', INK, 1, BORDER),
        'subtle': (INPUT_BG, '#E3E8F8', INK_SOFT, 0, INPUT_BG),
        'ghost': ('transparent', '#E8ECFA', INK_SOFT, 0, BORDER),
        'danger': (DANGER_SOFT, '#FAD7DF', DANGER, 0, DANGER_SOFT),
        'success': (SUCCESS_SOFT, '#CDF2E6', SUCCESS, 0, SUCCESS_SOFT),
    }
    fg, hover, txt, bw, bc = styles.get(variant, styles['secondary'])
    kw.setdefault('corner_radius', height // 2)  # Full pill buttons!
    if icon_name and 'image' not in kw:
        kw['image'] = icon(icon_name, txt, size=max(14, size + 3))
        kw.setdefault('compound', 'left')
    return ctk.CTkButton(
        parent,
        text=text,
        command=command,
        font=font(size, True),
        height=height,
        fg_color=fg,
        hover_color=hover,
        text_color=txt,
        border_width=bw,
        border_color=bc,
        **kw,
    )


def entry(parent, textvariable=None, placeholder='', height=38, size=13, radius=13, **kw):
    kw.setdefault('corner_radius', radius)
    kw.setdefault('fg_color', INPUT_BG)
    kw.setdefault('border_color', INPUT_BG)
    kw.setdefault('border_width', 1)
    kw.setdefault('text_color', INK)
    idle_fg = kw['fg_color']
    idle_border = kw['border_color']
    entry_kw = dict(kw)
    if textvariable is not None:
        entry_kw['textvariable'] = textvariable
    widget = ctk.CTkEntry(
        parent,
        placeholder_text=placeholder,
        height=height,
        font=font(size),
        **entry_kw,
    )
    widget.bind('<FocusIn>', lambda _e: widget.configure(border_color=ACCENT, fg_color=SURFACE), add='+')
    widget.bind('<FocusOut>', lambda _e: widget.configure(border_color=idle_border, fg_color=idle_fg), add='+')
    return widget


def option_menu(parent, values, command=None, variable=None, height=36, size=12, **kw):
    kw.setdefault('corner_radius', 14)
    kw.setdefault('fg_color', INPUT_BG)
    kw.setdefault('button_color', '#DDE3F8')
    kw.setdefault('button_hover_color', '#CED7F5')
    kw.setdefault('text_color', INK)
    kw.setdefault('dropdown_fg_color', SURFACE)
    kw.setdefault('dropdown_hover_color', ACCENT_SOFT)
    kw.setdefault('dropdown_text_color', INK)
    return ctk.CTkOptionMenu(
        parent,
        values=values,
        command=command,
        variable=variable,
        font=font(size),
        height=height,
        **kw,
    )


def divider(parent, **kw):
    return ctk.CTkFrame(parent, height=1, fg_color=BORDER, **kw)


def refresh_segmented_contrast(seg):
    """Crisp white text on active pill segment, soft ink on inactive segments."""
    try:
        current = seg.get()
        for name, b in getattr(seg, '_buttons_dict', {}).items():
            b.configure(text_color=SURFACE if name == current else INK_SOFT)
    except Exception:
        pass


def configure_treeview(root, style_name='ScoreDesk.Treeview', rowheight=40):
    style = ttk.Style(root)
    try:
        style.theme_use('clam')
    except Exception:
        pass
    style.configure(
        style_name,
        background=SURFACE,
        fieldbackground=SURFACE,
        foreground=INK,
        rowheight=rowheight,
        borderwidth=0,
        relief='flat',
        font=font(11),
    )
    style.configure(
        f'{style_name}.Heading',
        background='#F5F7FE',
        foreground=MUTED,
        relief='flat',
        borderwidth=0,
        font=font(10, True),
        padding=(12, 10),
    )
    style.map(
        style_name,
        background=[('selected', ACCENT_SOFT)],
        foreground=[('selected', ACCENT)],
    )
    style.map(
        f'{style_name}.Heading',
        background=[('active', '#EAEEFC')],
    )
    return style


def styled_table(parent, columns, widths, height=9, style_name='ScoreDesk.Treeview', hscroll=False):
    frame = tk.Frame(parent, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
    frame.grid_rowconfigure(0, weight=1)
    frame.grid_columnconfigure(0, weight=1)
    view = ttk.Treeview(
        frame,
        columns=list(columns),
        show='headings',
        selectmode='browse',
        height=height,
        style=style_name,
    )
    for (key, title), width in zip(columns.items(), widths):
        view.heading(key, text=title)
        view.column(key, width=width, minwidth=50, stretch=True, anchor='w')
    sy = ttk.Scrollbar(frame, orient='vertical', command=view.yview)
    view.configure(yscrollcommand=sy.set)
    view.grid(row=0, column=0, sticky='nsew')
    sy.grid(row=0, column=1, sticky='ns')
    if hscroll:
        sx = ttk.Scrollbar(frame, orient='horizontal', command=view.xview)
        view.configure(xscrollcommand=sx.set)
        sx.grid(row=1, column=0, sticky='ew')
    view.tag_configure('alternate', background='#F8FAFF')
    return frame, view
