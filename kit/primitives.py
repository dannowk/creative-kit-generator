"""Image and typography primitives, with no brand inside.

Ported from the CDI engine (gerar_templates_v3.py / processar_campanha.py / gerar_concept4.py).
Colors, fonts and texts come in as parameters — the visual result is the same as the original.
"""

import math

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageStat

LANCZOS = Image.LANCZOS


# ---------------------------------------------------------------- vector recorder
# When REC is a list, every draw call below is also recorded (piece coordinates, after
# REC_OFF translation) so the SVG exporter can rebuild text and shapes as true vector.
REC = None
REC_OFF = (0, 0)


def _rec(kind, **kw):
    if REC is None:
        return
    dx, dy = REC_OFF
    if "x" in kw:
        kw["x"], kw["y"] = kw["x"] + dx, kw["y"] + dy
    if "box" in kw:
        b = kw["box"]
        kw["box"] = [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy]
    if "pts" in kw:
        kw["pts"] = [[p[0] + dx, p[1] + dy] for p in kw["pts"]]
    REC.append(dict(kind=kind, **kw))


def dtext(draw, xy, text, font, fill, anchor="ls"):
    draw.text(xy, text, font=font, fill=fill, anchor=anchor)
    _rec("text", x=xy[0], y=xy[1], text=text, font=font, fill=tuple(fill), anchor=anchor)


def drect(draw, box, fill=None, radius=0, outline=None, width=1):
    if radius:
        draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)
    else:
        draw.rectangle(box, fill=fill, outline=outline, width=width)
    _rec("rect", box=list(box), radius=radius,
         fill=tuple(fill) if fill else None, outline=tuple(outline) if outline else None,
         width=width)


def dellipse(draw, box, fill=None, outline=None, width=1):
    draw.ellipse(box, fill=fill, outline=outline, width=width)
    _rec("ellipse", box=list(box), fill=tuple(fill) if fill else None,
         outline=tuple(outline) if outline else None, width=width)


def dpolygon(draw, pts, fill):
    draw.polygon(pts, fill=fill)
    _rec("polygon", pts=[list(p) for p in pts], fill=tuple(fill))


def dline(draw, pts, fill, width=1, joint=None):
    draw.line(pts, fill=fill, width=width, joint=joint)
    _rec("line", pts=[list(p) for p in pts], fill=tuple(fill), width=width)


# ---------------------------------------------------------------- photo geometry
def resize_and_crop(img, size, pan=(0, 0), zoom=1.0):
    tw, th = size
    ratio = max(tw / img.width, th / img.height) * max(1.0, zoom)
    nw, nh = round(img.width * ratio), round(img.height * ratio)
    img = img.resize((nw, nh), LANCZOS)
    left = _pan_origin((nw - tw) // 2, nw - tw, pan[0])
    top = _pan_origin((nh - th) // 2, nh - th, pan[1])
    return img.crop((left, top, left + tw, top + th))


def _pan_origin(base, slack, frac):
    """Shift a crop window by frac (-1..1) of half the available slack, clamped."""
    return max(0, min(slack, round(base + frac * slack / 2)))


def pan_slack(img, w, h, fit="cover", zoom=0.74, zoom_s=1.0):
    """Pixels of source image available to pan inside the frame, per axis."""
    if fit == "closeup":
        ch = img.height * zoom
        cw = ch * w / h
        if cw > img.width:
            cw, ch = img.width, img.width * h / w
        return (img.width - cw, img.height - ch)
    ratio = max(w / img.width, h / img.height)
    if fit == "subject":
        ratio *= max(1.0, zoom_s)
    return (img.width * ratio - w, img.height * ratio - h)


def subject_center(img):
    """Horizontal center of the person via edge energy in the face/torso band, pulled toward center."""
    small = img.convert("L").resize((640, 360)).filter(ImageFilter.FIND_EDGES)
    cols = [ImageStat.Stat(small.crop((x * 16, 40, x * 16 + 16, 250))).mean[0] for x in range(40)]
    weights = [max(0, c - 6) ** 2 for c in cols]
    centroid = sum((i + 0.5) * w for i, w in enumerate(weights)) / max(1, sum(weights)) / 40
    return 0.5 + (centroid - 0.5) * 0.6


def crop(img, w, h, center, subject_at=0.5, y_bias=0.15, zoom=1.0, pan=(0, 0), pz=1.0):
    """Cover w×h with the person at horizontal position subject_at; crops more below than above.
    `pz` (editor photo zoom) tightens the crop window around its center, then pans it."""
    ratio = max(w / img.width, h / img.height) * max(1.0, zoom)
    sw, sh = round(img.width * ratio), round(img.height * ratio)
    scaled = img.resize((sw, sh), LANCZOS)
    x0 = max(0, min(round(center * sw - subject_at * w), sw - w))
    y0 = round((sh - h) * y_bias)
    if pz > 1:
        cw, ch = w / pz, h / pz
        x0 = _pan_origin(x0 + (w - cw) / 2, sw - cw, pan[0])
        y0 = _pan_origin(y0 + (h - ch) / 2, sh - ch, pan[1])
        return scaled.crop((round(x0), round(y0), round(x0 + cw), round(y0 + ch))).resize((w, h), LANCZOS)
    x0 = _pan_origin(x0, sw - w, pan[0])
    y0 = _pan_origin(y0, sh - h, pan[1])
    return scaled.crop((x0, y0, x0 + w, y0 + h))


def closeup(img, w, h, fx, zoom, face_at=0.38, fx_at=0.5, face_y=0.27, pan=(0, 0), pz=1.0):
    """w:h window with height zoom×photo height, subject at fx and at height face_at.
    `pz` (editor photo zoom) tightens the window around its center, then pans it."""
    ch = img.height * zoom
    cw = ch * w / h
    if cw > img.width:
        cw, ch = img.width, img.width * h / w
    x0 = min(max(fx * img.width - fx_at * cw, 0), img.width - cw)
    y0 = min(max(face_y * img.height - face_at * ch, 0), img.height - ch)
    if pz > 1:
        cw2, ch2 = cw / pz, ch / pz
        x0 += (cw - cw2) / 2
        y0 += (ch - ch2) / 2
        cw, ch = cw2, ch2
    x0 = _pan_origin(x0, img.width - cw, pan[0])
    y0 = _pan_origin(y0, img.height - ch, pan[1])
    return img.crop((round(x0), round(y0), round(x0 + cw), round(y0 + ch))).resize((w, h), LANCZOS)


# ---------------------------------------------------------------- film and logo
def multiply_overlay(base, overlay):
    """Multiply as in Photoshop: multiplies the colors and uses the film's alpha as mask."""
    base = base.convert("RGBA")
    overlay = overlay.convert("RGBA")
    mult = ImageChops.multiply(base.convert("RGB"), overlay.convert("RGB")).convert("RGBA")
    mult.putalpha(overlay.getchannel("A"))
    return Image.alpha_composite(base, mult)


def multiply_color(base, color, alpha=1.0):
    film = Image.new("RGBA", base.size, tuple(color) + (round(255 * alpha),))
    return multiply_overlay(base, film)


def sized_logo(logo, width, max_w_ratio=0.36, max_h_ratio=0.18, canvas=None):
    """Logo scales by √(W×H) to occupy the same visual fraction in any format."""
    if canvas is not None:
        w, h = canvas
        width = min(width, w * max_w_ratio, h * max_h_ratio * logo.width / logo.height)
    width = max(1, round(width))
    return logo.resize((width, round(logo.height * width / logo.width)), LANCZOS)


def ink_logo(logo, ink):
    out = Image.new("RGBA", logo.size, tuple(ink) + (0,))
    out.putalpha(logo.getchannel("A"))
    return out


# ---------------------------------------------------------------- grading
def grade(img, vignette=0.45, grain=7, shadow=(0.02, 0.07, 0.09), light=(1.0, 0.86, 0.7), seed=7):
    img = ImageEnhance.Contrast(img).enhance(1.1)
    img = ImageEnhance.Color(img).enhance(0.9)
    a = np.asarray(img).astype(np.float32) / 255
    lum = a.mean(axis=2, keepdims=True)
    a = a + (1 - lum) ** 2 * (np.array(shadow) - a) * 0.35
    a = a + lum ** 2 * (np.array(light) - a) * 0.12
    h, w = a.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.sqrt(((xx - w / 2) / (w / 2)) ** 2 + ((yy - h * 0.42) / (h * 0.7)) ** 2)
    a *= 1 - vignette * np.clip(d - 0.55, 0, 1)[..., None]
    a += np.random.default_rng(seed).normal(0, grain / 255, (h, w, 1))
    return Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8))


def fade_to(img, color, start, end, horizontal=False, flip=False):
    """Fade to `color` between start and end (fraction of the length, 0 = photo side)."""
    w, h = img.size
    n = w if horizontal else h
    line = Image.new("L", (n, 1))
    for i in range(n):
        t = min(1, max(0, (i / n - start) / (end - start)))
        line.putpixel((i, 0), round(255 * t * t * (3 - 2 * t)))
    mask = line.resize((w, h)) if horizontal else line.rotate(-90, expand=True).resize((w, h))
    if flip:
        mask = mask.transpose(Image.FLIP_LEFT_RIGHT if horizontal else Image.FLIP_TOP_BOTTOM)
    out = img.copy()
    out.paste(Image.new("RGB", (w, h), tuple(color)), (0, 0), mask)
    return out


def light_leak(img, corner="tl", strength=0.35, color=(1.0, 0.5, 0.1)):
    w, h = img.size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = (0 if "l" in corner else w), (0 if "t" in corner else h)
    t = np.clip(1 - np.hypot(xx - cx, yy - cy) / (0.75 * max(w, h)), 0, 1) ** 2 * strength
    a = np.asarray(img.convert("RGB")).astype(np.float32) / 255
    leak = np.array(color, dtype=np.float32)
    a = 1 - (1 - a) * (1 - leak[None, None, :] * t[..., None])
    return Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8))


# ---------------------------------------------------------------- texture
def _rng(seed):
    return np.random.default_rng(seed)


def film_texture(img, grain=6, dust=1.0, seed=3):
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    h, w = a.shape[:2]
    r = _rng(seed)
    a += r.normal(0, grain, (h, w, 1))
    layer = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(layer)
    for _ in range(int(w * h / 9000 * dust)):
        x, y, s = r.integers(0, w), r.integers(0, h), r.uniform(0.6, 2.2)
        d.ellipse([x, y, x + s, y + s], fill=int(r.uniform(40, 120)))
    for _ in range(int(6 * dust)):
        x, y0 = r.integers(0, w), r.integers(0, h)
        d.line([x, y0, x + r.uniform(-3, 3), y0 + r.uniform(h * 0.1, h * 0.4)],
               fill=int(r.uniform(20, 55)), width=1)
    layer = layer.filter(ImageFilter.GaussianBlur(0.5))
    a += np.asarray(layer).astype(np.float32)[..., None] * 0.6
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def paper(w, h, base=(244, 239, 230), seed=5):
    r = _rng(seed)
    low = Image.fromarray(r.normal(128, 40, (h // 40 + 2, w // 40 + 2)).clip(0, 255).astype(np.uint8))
    low = np.asarray(low.resize((w, h), Image.BICUBIC)).astype(np.float32) / 255 - 0.5
    fine = r.normal(0, 1, (h, w)).astype(np.float32)
    fib = Image.new("L", (w, h), 128)
    d = ImageDraw.Draw(fib)
    for _ in range(int(w * h / 2500)):
        x, y, ang, ln = r.uniform(0, w), r.uniform(0, h), r.uniform(0, 6.28), r.uniform(4, 14)
        d.line([x, y, x + np.cos(ang) * ln, y + np.sin(ang) * ln], fill=int(r.choice([108, 150])), width=1)
    fibers = (np.asarray(fib.filter(ImageFilter.GaussianBlur(0.4))).astype(np.float32) - 128) / 128
    a = np.array(base, dtype=np.float32)[None, None, :] * (
        1 + low[..., None] * 0.05 + fine[..., None] * 0.012 + fibers[..., None] * 0.06)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def halftone(size, corner, color, opacity=0.45, step=None, reach=0.9):
    """Large dots in the corner that shrink until they vanish. corner: tl tr bl br. Returns RGBA."""
    w, h = size
    step = step or max(10, round(min(w, h) * 0.032))
    sc = 2
    layer = Image.new("L", (w * sc, h * sc), 0)
    d = ImageDraw.Draw(layer)
    cx, cy = (0 if "l" in corner else w), (0 if "t" in corner else h)
    far = reach * max(w, h)
    for gy in range(0, h + step, step):
        for gx in range(0, w + step, step):
            ox = gx + (step / 2 if (gy // step) % 2 else 0)
            t = 1 - min(1, np.hypot(ox - cx, gy - cy) / far)
            rad = step * 0.48 * t ** 1.2
            if rad > 0.7:
                d.ellipse([(ox - rad) * sc, (gy - rad) * sc, (ox + rad) * sc, (gy + rad) * sc], fill=255)
    mask = layer.resize((w, h), LANCZOS).point(lambda v: round(v * opacity))
    out = Image.new("RGBA", (w, h), tuple(color) + (0,))
    out.putalpha(mask)
    return out


# ---------------------------------------------------------------- typography
def tokens(text):
    """[bracket] marks the highlight word; may span several words."""
    out, marked = [], False
    for raw in text.replace("\n", " \ue000 ").split():
        if raw == "\ue000":  # explicit line break in the copy
            out.append(("\n", False))
            continue
        start = raw.startswith("[")
        marked = marked or start
        out.append((raw.replace("[", "").replace("]", ""), marked))
        if "]" in raw:
            marked = False
    return out


def ft(spec, size):
    path, index = spec
    return ImageFont.truetype(path, max(1, round(size)), index=index)


def draw_copy(canvas, x, y_bottom, width, max_h, text, start, color, font_style,
              align="left", accent=(255, 158, 0), min_size=14, max_lines=4, metrics=None):
    """Weight contrast: marked word in a heavier/condensed/italic font, in the accent color.
    Shrinks until it fits max_lines and max_h. Ends at y_bottom; returns the top."""
    base_spec, acc_spec = font_style["base"], font_style["accent"]
    acc_scale = font_style.get("accent_scale", 1.2)
    acc_upper = font_style.get("accent_upper", True)
    underline = font_style.get("underline", True)
    nobreak = font_style.get("nobreak", [])
    words = _apply_nobreak(tokens(text), nobreak)

    size, lines, base, acc = start, None, None, None
    while size > min_size:
        base, acc = ft(base_spec, size), ft(acc_spec, size * acc_scale)

        def wl(wd):
            return (acc if wd[1] else base).getlength(wd[0].upper() if wd[1] and acc_upper else wd[0])

        cand, cur = [], []
        for wd in words:
            if wd[0] == "\n":
                if cur:
                    cand.append(cur)
                    cur = []
                continue
            if sum(wl(t) for t in cur + [wd]) + base.getlength(" ") * len(cur) <= width:
                cur.append(wd)
            elif cur and wl(wd) <= width:
                cand.append(cur)
                cur = [wd]
            else:
                cand = None
                break
        if cand is not None:
            cand.append(cur)
            lines = cand
            if len(cand) <= max_lines and len(cand) * size * 1.12 <= max_h:
                break
        size -= 2

    if lines is None:
        lines = [[w] for w in words if w[0] != "\n"]
    if metrics is not None:
        metrics["size"] = size
        metrics["lines"] = len(lines)
    lead = round(size * 1.12)
    draw = ImageDraw.Draw(canvas)
    space = base.getlength(" ")
    y = y_bottom - lead * (len(lines) - 1)
    for line in lines:
        total = sum(wl(t) for t in line) + space * (len(line) - 1)
        cx = x + (width - total) / 2 if align == "center" else x
        for wd in line:
            if wd[1]:
                label = wd[0].upper() if acc_upper else wd[0]
                dtext(draw, (cx, y), label, font=acc, fill=tuple(accent), anchor="ls")
                if underline:
                    aw = acc.getlength(label)
                    t = size * 0.075
                    yy = y + size * 0.14
                    dpolygon(draw, [(cx - size * 0.04, yy + t), (cx + aw * 0.98, yy - t * 0.5),
                                    (cx + aw, yy + t * 0.6), (cx, yy + t * 1.9)], fill=tuple(accent))
            else:
                dtext(draw, (cx, y), wd[0], font=base, fill=tuple(color), anchor="ls")
            cx += wl(wd) + space
        y += lead
    return y_bottom - lead * (len(lines) - 1) - size * 0.75


def _apply_nobreak(words, phrases):
    """Glue with non-breaking spaces the terms the brand forbids breaking across two lines."""
    if not phrases:
        return words
    joined = "\u00a0"
    out, i = [], 0
    lowered = [w[0].lower() for w in words]
    targets = [[t.lower() for t in p.split()] for p in phrases]
    while i < len(words):
        hit = next((t for t in targets if lowered[i:i + len(t)] == t), None)
        if hit:
            n = len(hit)
            out.append((joined.join(w[0] for w in words[i:i + n]), any(w[1] for w in words[i:i + n])))
            i += n
        else:
            out.append(words[i])
            i += 1
    return out


def tracked(draw, xy, text, font, fill, track, anchor="l"):
    total = sum(font.getlength(c) for c in text) + track * (len(text) - 1)
    x, y = xy
    x -= {"l": 0, "m": total / 2, "r": total}[anchor]
    for c in text:
        dtext(draw, (x, y), c, font=font, fill=tuple(fill), anchor="ls")
        x += font.getlength(c) + track


def kicker(canvas, x, y, text, size, info_spec, color=(255, 255, 255),
           accent=(255, 158, 0), anchor="l", dot=True):
    draw = ImageDraw.Draw(canvas)
    if anchor == "l":
        avail = canvas.width * 0.96 - x - size * 1.4
        while size > 10 and sum(ft(info_spec, size).getlength(c) for c in text.upper()) \
                + size * 0.18 * (len(text) - 1) > avail:
            size -= 1
    font = ft(info_spec, size)
    off = 0
    if dot:
        r = size * 0.32
        cx = x if anchor == "l" else x - (
            sum(font.getlength(c) for c in text.upper()) + size * 0.18 * (len(text) - 1)) / 2 - r * 2.4
        dellipse(draw, [cx, y - size * 0.5 - r, cx + 2 * r, y - size * 0.5 + r], fill=tuple(accent))
        off = 2 * r + size * 0.5 if anchor == "l" else 0
    tracked(draw, (x + off, y), text.upper(), font, color, size * 0.18, anchor)


def cta_text(canvas, x, y, size, label, info_spec, color=(255, 255, 255),
             accent=(255, 158, 0), align="l", arrow="→", underline=True):
    draw = ImageDraw.Draw(canvas)
    font = ft(info_spec, size)
    label = f"{label}  {arrow}" if arrow else label
    if align == "m":
        x -= font.getlength(label) / 2
    dtext(draw, (x, y), label, font=font, fill=tuple(color), anchor="ls")
    if underline:
        lw = font.getlength(label)
        drect(draw, [x, y + size * 0.3, x + lw, y + size * 0.3 + max(2, size * 0.09)], fill=tuple(accent))


# ---------------------------------------------------------------- contact sheets
def contact_sheet(paths, out_path, thumb_h=420, cols=None, bg=(225, 228, 232), pad=12):
    """Thumbnail grid with normalized height — for batch review."""
    thumbs = []
    for p in paths:
        t = Image.open(p).convert("RGB")
        thumbs.append(t.resize((max(1, round(t.width * thumb_h / t.height)), thumb_h), LANCZOS))
    if not thumbs:
        return None
    cols = cols or len(thumbs)
    rows = [thumbs[i:i + cols] for i in range(0, len(thumbs), cols)]
    width = max(sum(t.width for t in r) + pad * (len(r) + 1) for r in rows)
    height = len(rows) * (thumb_h + pad) + pad
    sheet = Image.new("RGB", (width, height), bg)
    for i, r in enumerate(rows):
        x = pad
        for t in r:
            sheet.paste(t, (x, pad + i * (thumb_h + pad)))
            x += t.width + pad
    sheet.save(out_path, "PNG", optimize=True)
    return out_path


# ---------------------------------------------------------------- shape ops
def gradient(w, h, c0, c1, angle=90):
    """Linear gradient RGB canvas. angle 0 = left->right, 90 = top->bottom."""
    a = math.radians(angle)
    dx, dy = math.cos(a), math.sin(a)
    ys, xs = np.mgrid[0:h, 0:w]
    proj = xs * dx + ys * dy
    proj = (proj - proj.min()) / max(1e-6, proj.max() - proj.min())
    c0 = np.asarray(c0, float)
    c1 = np.asarray(c1, float)
    arr = c0[None, None, :] + (c1 - c0)[None, None, :] * proj[:, :, None]
    return Image.fromarray(arr.astype("uint8"))


def grid_overlay(w, h, spacing, color, opacity=0.08, diagonal=False, thickness=1):
    """Fine line grid (square, or 45° parallel lines) as an RGBA overlay."""
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    fill = tuple(color) + (max(0, min(255, round(255 * opacity))),)
    sp = max(2, round(spacing))
    t = max(1, round(thickness))
    if diagonal:
        step = max(2, round(sp * math.sqrt(2)))
        for c in range(-h, w + h, step):
            d.line([(c, 0), (c + h, h)], fill=fill, width=t)
    else:
        for x in range(0, w, sp):
            d.line([(x, 0), (x, h)], fill=fill, width=t)
        for y in range(0, h, sp):
            d.line([(0, y), (w, y)], fill=fill, width=t)
    return ov


def wave_band(w, h, height, amplitude, color, opacity=1.0, edge="bottom", phase=0.0, cycles=1.5):
    """A filled band whose inner edge is a sine curve — the curved light wave."""
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    fill = tuple(color) + (max(0, min(255, round(255 * opacity))),)
    n = 96
    pts = []
    for i in range(n + 1):
        x = w * i / n
        off = amplitude * math.sin(i / n * cycles * 2 * math.pi + phase * 2 * math.pi)
        pts.append((x, (h - height + off) if edge == "bottom" else (height + off)))
    poly = pts + ([(w, h), (0, h)] if edge == "bottom" else [(w, 0), (0, 0)])
    d.polygon(poly, fill=fill)
    return ov


def chip_icon(d, cx, cy, r, color, glyph="check"):
    """A filled circle icon with a white mark (check / dot / ring)."""
    dellipse(d, [cx - r, cy - r, cx + r, cy + r], fill=tuple(color) + (255,))
    if glyph == "dot":
        dellipse(d, [cx - r * 0.32, cy - r * 0.32, cx + r * 0.32, cy + r * 0.32], fill=(255, 255, 255, 255))
    elif glyph == "ring":
        dellipse(d, [cx - r * 0.5, cy - r * 0.5, cx + r * 0.5, cy + r * 0.5],
                 outline=(255, 255, 255, 255), width=max(1, round(r * 0.18)))
    else:  # check
        w = max(1, round(r * 0.22))
        dline(d, [(cx - r * 0.42, cy), (cx - r * 0.1, cy + r * 0.34), (cx + r * 0.46, cy - r * 0.36)],
              fill=(255, 255, 255, 255), width=w, joint="curve")