"""SVG export of a piece: the base plate and the photo/logo cutouts stay embedded rasters
(they are pixels by nature), while every text and shape of the movable layers is rebuilt
as true vector — editable words, rects and ellipses — with the brand fonts embedded so
the file renders identically anywhere. Editor overrides (move/pan/z/zoom/size) apply as
group transforms, so the download matches the canvas state, saved or not."""

import base64
import io
import os
from xml.sax.saxutils import escape

from . import primitives as P
from . import render as R


def _b64(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _hex(fill):
    if fill is None:
        return "none", 1.0
    a = fill[3] / 255 if len(fill) > 3 else 1.0
    return "#{:02X}{:02X}{:02X}".format(*fill[:3]), a


def _font_key(font):
    return (getattr(font, "path", ""), getattr(font, "index", 0) or 0)


def _font_css(fonts):
    css = []
    for (path, index), family in fonts.items():
        if not path or not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            data = base64.b64encode(f.read()).decode()
        fmt = "opentype" if path.lower().endswith(".otf") else "truetype"
        css.append("@font-face{font-family:'%s';src:url(data:font/%s;base64,%s) format('%s');}"
                   % (family, fmt, data, fmt))
    return "".join(css)


def _text_el(rec, fonts):
    font = rec["font"]
    key = _font_key(font)
    family = fonts[key]
    size = getattr(font, "size", 12)
    anchor = rec.get("anchor", "ls")
    h, v = anchor[0], anchor[1]
    x, y = rec["x"], rec["y"]
    if v == "m":
        asc, desc = font.getmetrics()
        y += (asc - desc) / 2
    ta = {"l": "start", "m": "middle", "r": "end"}.get(h, "start")
    fill, op = _hex(rec["fill"])
    return ('<text x="%.2f" y="%.2f" font-family="%s" font-size="%s" fill="%s"%s%s '
            'font-kerning="none" font-variant-ligatures="none">%s</text>'
            % (x, y, family, size, fill,
               ' fill-opacity="%.3f"' % op if op < 1 else "",
               ' text-anchor="%s"' % ta if ta != "start" else "",
               escape(str(rec["text"]))))


def _shape_el(rec):
    kind = rec["kind"]
    if kind == "rect":
        b = rec["box"]
        fill, op = _hex(rec.get("fill"))
        stroke, sop = _hex(rec.get("outline"))
        r = rec.get("radius") or 0
        return ('<rect x="%.2f" y="%.2f" width="%.2f" height="%.2f"%s fill="%s"%s%s%s/>'
                % (b[0], b[1], b[2] - b[0], b[3] - b[1],
                   ' rx="%.2f"' % r if r else "", fill,
                   ' fill-opacity="%.3f"' % op if op < 1 else "",
                   ' stroke="%s" stroke-width="%s"' % (stroke, rec.get("width", 1))
                   if rec.get("outline") else "",
                   ' stroke-opacity="%.3f"' % sop if rec.get("outline") and sop < 1 else ""))
    if kind == "ellipse":
        b = rec["box"]
        fill, op = _hex(rec.get("fill"))
        stroke, sop = _hex(rec.get("outline"))
        return ('<ellipse cx="%.2f" cy="%.2f" rx="%.2f" ry="%.2f" fill="%s"%s%s%s/>'
                % ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, (b[2] - b[0]) / 2, (b[3] - b[1]) / 2,
                   fill, ' fill-opacity="%.3f"' % op if op < 1 else "",
                   ' stroke="%s" stroke-width="%s"' % (stroke, rec.get("width", 1))
                   if rec.get("outline") else "",
                   ' stroke-opacity="%.3f"' % sop if rec.get("outline") and sop < 1 else ""))
    pts = " ".join("%.2f,%.2f" % (p[0], p[1]) for p in rec["pts"])
    if kind == "polygon":
        fill, op = _hex(rec["fill"])
        return '<polygon points="%s" fill="%s"%s/>' % (
            pts, fill, ' fill-opacity="%.3f"' % op if op < 1 else "")
    fill, op = _hex(rec["fill"])
    return '<polyline points="%s" fill="none" stroke="%s" stroke-width="%s"%s stroke-linejoin="round"/>' % (
        pts, fill, rec.get("width", 1), ' stroke-opacity="%.3f"' % op if op < 1 else "")


def _transform(move, center, factor):
    mx, my = move
    cx, cy = center
    t = "translate(%.2f,%.2f)" % (mx, my)
    if abs(factor - 1) > 0.0005:
        t += " translate(%.2f,%.2f) scale(%.4f) translate(%.2f,%.2f)" % (cx, cy, factor, -cx, -cy)
    return t


def build(spec, brand, geo, photo=None, fx=0.5, logo=None, copy=None, extra=None,
          move=None, pan=None, z=None, zoom=None, size=None, saved_size=None):
    """Return the SVG document of one piece in the given editor state."""
    move = move or {}
    pan = pan or {}
    z = z or {}
    zoom = zoom or {}
    size = size or {}
    saved_size = saved_size or {}
    layers, _ = R._layers(spec, geo)
    units = R.movable_units(layers)
    kw = dict(photo=photo, fx=fx, logo=logo, copy=copy, extra=extra)
    skip = set().union(*units.values()) if units else set()
    w, h = geo["w"], geo["h"]
    base = R.render(spec, brand, geo, skip=skip, **kw)
    body = ['<image x="0" y="0" width="%d" height="%d" xlink:href="data:image/png;base64,%s"/>'
            % (w, h, _b64(base))]
    fonts = {}
    groups = []
    for key, unit in sorted(units.items(), key=lambda kv: (z.get(kv[0], kv[0]), kv[0])):
        ops = {layers[i].get("op") for i in unit}
        m = move.get(key, (0, 0))
        f = max(0.25, min(3.0, float(size.get(key, 1))))
        if ops & {"photo", "logo"}:
            sf = max(0.25, min(3.0, float(saved_size.get(key, 1))))
            tr = {}
            cut = R.render(spec, brand, geo, trace=tr, only=unit, pan=pan, zoom=zoom,
                           size=saved_size, **kw)
            els = tr.get("elements") or []
            cx = (min(e["box"][0] for e in els) + max(e["box"][2] for e in els)) / 2 if els else w / 2
            cy = (min(e["box"][1] for e in els) + max(e["box"][3] for e in els)) / 2 if els else h / 2
            inner = ('<image x="0" y="0" width="%d" height="%d" xlink:href="data:image/png;base64,%s"/>'
                     % (w, h, _b64(cut)))
            groups.append('<g transform="%s">%s</g>' % (_transform(m, (cx, cy), f / sf), inner))
        else:
            rec = []
            P.REC, P.REC_OFF = rec, (0, 0)
            try:
                tr = {}
                R.render(spec, brand, geo, trace=tr, only=unit, **kw)
            finally:
                P.REC, P.REC_OFF = None, (0, 0)
            els = tr.get("elements") or []
            cx = (min(e["box"][0] for e in els) + max(e["box"][2] for e in els)) / 2 if els else w / 2
            cy = (min(e["box"][1] for e in els) + max(e["box"][3] for e in els)) / 2 if els else h / 2
            inner = []
            for r in rec:
                if r["kind"] == "text":
                    if not str(r["text"]).strip():
                        continue
                    key_f = _font_key(r["font"])
                    if key_f not in fonts:
                        fonts[key_f] = "ckf%d" % len(fonts)
                    inner.append(_text_el(r, fonts))
                else:
                    inner.append(_shape_el(r))
            groups.append('<g transform="%s">%s</g>'
                          % (_transform(m, (cx, cy), f), "".join(inner)))
    css = _font_css(fonts)
    style = "<style>%s</style>" % css if css else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            'width="%d" height="%d" viewBox="0 0 %d %d">%s%s%s</svg>'
            % (w, h, w, h, style, "".join(body), "".join(groups)))