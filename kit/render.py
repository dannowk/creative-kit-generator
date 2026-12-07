"""Template spec interpreter: declarative layers -> primitives.

The `op` vocabulary is exactly the set of primitives that already existed in the CDI
engine. Positions accept arithmetic over w/h/scale/m/top/bottom, evaluated with a
restricted AST — a brand spec is data, not code, and cannot execute anything arbitrary.
"""

import ast
import operator
import os

import yaml
from PIL import Image

from . import primitives as P

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
        ast.Pow: operator.pow}

OPS = ("canvas", "paper", "gradient", "grid", "wave", "photo", "paste", "grade", "fade_to",
       "light_leak", "film_texture", "multiply", "halftone", "rule", "card", "badge", "pill", "marker",
       "logo", "text", "kicker", "cta", "tracked")
# Ops that paint background/image: skipped in overlay mode (only brand/text over transparency).
BG_OPS = {"canvas", "paper", "gradient", "grid", "wave", "photo", "paste", "grade", "fade_to",
          "light_leak", "film_texture", "multiply", "halftone"}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {"round": round, "min": min, "max": max, "abs": abs, "int": int, "float": float}
_CMP = {ast.Lt: operator.lt, ast.Gt: operator.gt, ast.LtE: operator.le,
        ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}


def evaluate(expr, vars_):
    """Evaluate a number or an arithmetic expression over the geometry variables."""
    if isinstance(expr, (int, float)):
        return expr
    if expr is None:
        return 0
    node = ast.parse(str(expr), mode="eval").body
    return _ev(node, vars_)


def _ev(node, v):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in v:
            return v[node.id]
        raise KeyError(f"Unknown variable in spec: {node.id}")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        return _BIN[type(node.op)](_ev(node.left, v), _ev(node.right, v))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_ev(node.operand, v))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMP:
        return _CMP[type(node.ops[0])](_ev(node.left, v), _ev(node.comparators[0], v))
    if isinstance(node, ast.IfExp):
        return _ev(node.body, v) if _ev(node.test, v) else _ev(node.orelse, v)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_ev(a, v) for a in node.args])
    raise ValueError(f"Expression not allowed in spec: {ast.dump(node)}")


def load_spec(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _layers(spec, geo):
    variants = spec.get("variants") or {}
    key = "wide" if geo["wide"] else "portrait"
    if geo["tight"] and "tight" in variants:
        key = "tight"
    branch = variants.get(key) or {}
    return branch.get("layers") or spec.get("layers") or [], branch.get("vars") or spec.get("vars") or {}


def _aa_shape(size, color, kind, ss=4):
    """Anti-aliased filled ellipse / pill: drawn at ss x resolution, shrunk with LANCZOS, used as alpha."""
    from PIL import ImageDraw
    w, h = size
    mask = Image.new("L", (w * ss, h * ss), 0)
    md = ImageDraw.Draw(mask)
    if kind == "ellipse":
        md.ellipse([0, 0, w * ss - 1, h * ss - 1], fill=255)
    else:
        md.rounded_rectangle([0, 0, w * ss - 1, h * ss - 1], radius=h * ss / 2, fill=255)
    mask = mask.resize((w, h), Image.LANCZOS)
    out = Image.new("RGBA", (w, h), tuple(color) + (0,))
    out.putalpha(mask)
    return out


def _ref(value, ctx):
    """copy.hook / program / cta -> text from the campaign context.
    An unresolved copy ref becomes empty, never the literal path on the piece."""
    if value is None:
        return ""
    cur = ctx
    for part in str(value).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return "" if str(value).startswith("copy.") else str(value)
    return cur if isinstance(cur, str) else str(cur)


def render(spec, brand, geo, photo=None, fx=0.5, logo=None, copy=None, extra=None, trace=None,
           transparent=False, move=None, only=None, skip=None, pan=None, z=None, zoom=None,
           size=None):
    """Render one piece. `photo` is the already-opened image; `fx` the subject center (0..1).

    If `trace` is a dict, it receives the face box and the rectangles of each element —
    that is what lets compliance prove nothing covered the subject.

    `transparent=True` returns only brand/text over transparent RGBA (video overlay):
    skips background/image ops and does not flatten to RGB.

    `move` maps a layer index to an (dx, dy) pixel offset applied to that layer's position —
    the per-piece layout editor writes these, so a drag survives the next re-render.

    `skip` drops those layer indices (the editor's base plate, without movable elements);
    `only` renders just those indices over transparency (one element cutout per layer).

    `pan` maps a photo layer index (or the editor's exposed unit index) to an (fx, fy)
    fraction (-1..1) shifting the crop window inside the frame — moving the image, not
    the frame. `zoom` maps the same indices to a photo zoom factor (>=1) tightening the
    crop around its center. `size` maps a movable unit index to a resize factor (0.25..3)
    scaling the whole unit around its box center; the unit is re-rendered at supersampled
    resolution so upscaled text and logos stay vector-crisp. `z` maps a movable layer index to a
    stacking rank: elements composite in rank order over the base plate (front/back control).
    """
    copy = copy or {}
    move = move or {}
    pan = pan or {}
    zoom = zoom or {}
    size = size or {}
    trace = trace if trace is not None else {}
    if (z or size) and only is None and skip is None:
        return _render_z(spec, brand, geo, photo, fx, logo, copy, extra, trace,
                         transparent, move, pan, z, zoom, size)
    solo = only is not None
    solo_f = solo_k = 1.0
    if solo and size:
        for key, unit in movable_units(_layers(spec, geo)[0]).items():
            if set(only) == set(unit) and key in size:
                solo_f = max(0.25, min(3.0, float(size[key])))
        solo_k = max(1.0, solo_f)
    if solo_k != 1:
        geo = {**geo, "w": round(geo["w"] * solo_k), "h": round(geo["h"] * solo_k),
               "scale": geo["scale"] * solo_k, "m": geo["m"] * solo_k,
               "top": geo["top"] * solo_k, "bottom": geo["bottom"] * solo_k}
        move = {i: (d[0] * solo_k, d[1] * solo_k) for i, d in move.items()}
    trace = trace if trace is not None else {}
    trace.setdefault("elements", [])
    ctx = {"copy": copy, **(extra or {})}
    for k in ("cta", "program", "campus", "brand_name", "disclaimer"):
        if k not in ctx:
            ctx[k] = copy.get(k, brand.data.get(k, ""))

    w, h = geo["w"], geo["h"]
    solo = only is not None
    if transparent or solo:
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    else:
        canvas = Image.new("RGB", (w, h), brand.color(spec.get("background", "black")))
    surface = None
    last_photo = {}

    logo_w = logo_h = 0
    if logo is not None:
        small = P.sized_logo(logo, round(geo["scale"] * brand.logo_scale))
        logo_w, logo_h = small.width, small.height

    v = {"w": w, "h": h, "scale": geo["scale"], "m": geo["m"], "top": geo["top"],
         "bottom": geo["bottom"], "logo_w": logo_w, "logo_h": logo_h,
         "ratio": h / w, "ar": w / h,
         "pi": 3.141592653589793, "true": 1, "false": 0}

    idx = 0

    def pos(expr, default=(0, 0)):
        if expr is None:
            base = default
        elif isinstance(expr, str):
            named = {"margin": (v["m"], v["m"]),
                     "top_left": (v["m"], v["top"]),
                     "bottom_left": (v["m"], v["bottom"]),
                     "bottom_right": (w - v["m"] - logo_w, v["bottom"] - logo_h),
                     "center": (w / 2, h / 2)}
            if expr not in named:
                raise ValueError(f"Unknown named position: {expr}")
            base = named[expr]
        else:
            base = tuple(evaluate(x, v) for x in expr)
        dx, dy = move.get(idx, (0, 0))
        return (base[0] + dx, base[1] + dy)

    def surface_for(layer):
        if transparent:
            return canvas
        return surface if layer.get("target") == "photo" else canvas

    v["zoom45"] = float(ctx.get("zoom45", 1) or 1)
    v["ybias45"] = float(ctx.get("ybias45", 0) or 0)
    v["ybias"] = float(ctx.get("ybias", 0) or 0)  # per-piece crop nudge (subject.json "<asset>@ybias")
    layers, spec_vars = _layers(spec, geo)
    if pan or zoom:
        # The editor keys photo pan/zoom by the exposed unit index (the paste layer when
        # the photo has no `at`); the crop happens at the photo layer — bridge the two.
        bridged_pan, bridged_zoom = dict(pan), dict(zoom)
        for key, unit in movable_units(layers).items():
            for li in sorted(unit):
                if layers[li].get("op") == "photo":
                    if key in pan:
                        bridged_pan.setdefault(li, pan[key])
                    if key in zoom:
                        bridged_zoom.setdefault(li, zoom[key])
        pan, zoom = bridged_pan, bridged_zoom
    for name, expr in spec_vars.items():
        v[name] = evaluate(expr, v)

    for li, layer in enumerate(layers):
        idx = li
        op = layer.get("op")
        if op is None:
            continue
        if layer.get("hide") is not None and evaluate(layer["hide"], v):
            continue  # per-format switch (e.g. no logo or CTA on 9:16)
        discard = bool(skip and li in skip) or (solo and li not in only)
        if discard:
            if op not in ("text", "pill"):
                continue
            # measure-only pass: later layers position off feedback vars (text_bottom,
            # pill_x/pill_w), so skipped text/pill still run — on a scratch canvas.
            saved_canvas, saved_trace = canvas, trace
            saved_rec = P.REC
            P.REC = None
            canvas, trace = canvas.copy(), {"elements": []}
        elif transparent and op in BG_OPS:
            continue

        if op == "canvas":
            canvas = Image.new("RGB", (w, h), brand.color(layer.get("color", "black")))

        elif op == "paper":
            canvas = P.paper(w, h, base=brand.color(layer.get("color", "paper"))).convert("RGBA")

        elif op == "gradient":
            canvas = P.gradient(w, h, brand.color(layer.get("from", "dark")),
                                brand.color(layer.get("to", "primary")), layer.get("angle", 90))

        elif op == "grid":
            ov = P.grid_overlay(w, h, evaluate(layer.get("spacing", "round(scale*0.06)"), v),
                                brand.color(layer.get("color", "white")), layer.get("opacity", 0.08),
                                diagonal=layer.get("diagonal", False),
                                thickness=evaluate(layer.get("thickness", 1), v))
            canvas = canvas.convert("RGBA")
            canvas.alpha_composite(ov)

        elif op == "wave":
            ov = P.wave_band(w, h, evaluate(layer.get("height", "round(h*0.12)"), v),
                             evaluate(layer.get("amplitude", "round(h*0.03)"), v),
                             brand.color(layer.get("color", "white")), layer.get("opacity", 1.0),
                             edge=layer.get("edge", "bottom"), phase=layer.get("phase", 0.0),
                             cycles=layer.get("cycles", 1.5))
            canvas = canvas.convert("RGBA")
            canvas.alpha_composite(ov)

        elif op == "photo":
            if photo is None:
                continue
            last_photo = layer
            size = layer.get("size") or [w, h]
            pw, ph = (round(evaluate(size[0], v)), round(evaluate(size[1], v)))
            fit = layer.get("fit", "cover")
            pn = tuple(pan.get(li, (0, 0)))
            pz = max(1.0, float(zoom.get(li, 1)))
            if fit == "closeup":
                surface = P.closeup(photo, pw, ph, fx, layer.get("zoom", 0.74),
                                    face_at=layer.get("face_at", 0.38),
                                    fx_at=layer.get("fx_at", 0.5),
                                    face_y=layer.get("face_y", 0.27), pan=pn, pz=pz)
            elif fit == "subject":
                surface = P.crop(photo, pw, ph, fx, subject_at=layer.get("subject_at", 0.5),
                                 y_bias=evaluate(layer.get("y_bias", 0.15), v),
                                 zoom=evaluate(layer.get("zoom_s", 1), v), pan=pn, pz=pz)
            else:
                surface = P.resize_and_crop(photo, (pw, ph), pan=pn, zoom=pz)
            if layer.get("at") is not None:
                at = tuple(round(x) for x in pos(layer["at"]))
                canvas.paste(surface.convert("RGBA") if canvas.mode == "RGBA" else surface, at)
                _record_face(trace, layer, at, pw, ph, fx)
                trace["elements"].append({"i": li, "op": "photo", "label": "Photo",
                                          "box": (at[0], at[1], at[0] + pw, at[1] + ph)})
                surface = None

        elif op == "paste":
            if surface is not None:
                at = tuple(round(x) for x in pos(layer.get("at", [0, 0])))
                canvas.paste(surface.convert("RGBA") if canvas.mode == "RGBA" else surface, at)
                _record_face(trace, last_photo, at, surface.width, surface.height, fx)
                trace["elements"].append({"i": li, "op": "photo", "label": "Photo",
                                          "box": (at[0], at[1], at[0] + surface.width,
                                                  at[1] + surface.height)})
                surface = None

        elif op == "grade":
            g = P.grade(surface_for(layer).convert("RGB"), vignette=layer.get("vignette", 0.45),
                        grain=layer.get("grain", 7))
            if layer.get("target") == "photo":
                surface = g
            else:
                canvas = g

        elif op == "fade_to":
            g = P.fade_to(surface_for(layer).convert("RGB"), brand.color(layer.get("color", "dark")),
                          layer.get("start", 0.5), layer.get("end", 0.8),
                          horizontal=layer.get("horizontal", False), flip=layer.get("flip", False))
            if layer.get("target") == "photo":
                surface = g
            else:
                canvas = g

        elif op == "light_leak":
            g = P.light_leak(surface_for(layer).convert("RGB"), corner=layer.get("corner", "tl"),
                             strength=layer.get("strength", 0.35),
                             color=tuple(c / 255 for c in brand.color(layer["color"])) if layer.get("color")
                             else (1.0, 0.5, 0.1))
            if layer.get("target") == "photo":
                surface = g
            else:
                canvas = g

        elif op == "film_texture":
            g = P.film_texture(surface_for(layer).convert("RGB"), grain=layer.get("grain", 6),
                               dust=layer.get("dust", 1.0))
            if layer.get("target") == "photo":
                surface = g
            else:
                canvas = g.convert("RGBA")

        elif op == "multiply":
            base = target(layer).convert("RGBA")
            if layer.get("image"):
                ov = Image.open(brand.asset_path(layer["image"])).convert("RGBA")
                ov = P.resize_and_crop(ov, base.size)
                g = P.multiply_overlay(base, ov)
            else:
                g = P.multiply_color(base, brand.color(layer.get("color", "primary")),
                                     alpha=layer.get("alpha", 1.0))
            if layer.get("target") == "photo":
                surface = g
            else:
                canvas = g

        elif op == "halftone":
            size = layer.get("size") or ["round(w*0.5)", "round(h*0.3)"]
            hw, hh = round(evaluate(size[0], v)), round(evaluate(size[1], v))
            tile = P.halftone((hw, hh), layer.get("corner", "br"),
                              brand.color(layer.get("color", "accent")),
                              opacity=layer.get("opacity", 0.45))
            canvas = canvas.convert("RGBA")
            at = pos(layer.get("at")) if layer.get("at") is not None else _corner_at(layer.get("corner", "br"), w, h, hw, hh)
            canvas.alpha_composite(tile, (round(at[0]), round(at[1])))

        elif op == "rule":
            canvas = canvas.convert("RGBA")
            from PIL import ImageDraw
            y = round(evaluate(layer.get("y", 0), v))
            t = max(1, round(evaluate(layer.get("thickness", "max(4, round(h*0.006))"), v)))
            ImageDraw.Draw(canvas).rectangle([0, y, w, y + t], fill=brand.color(layer.get("color", "accent")))

        elif op == "card":
            canvas = canvas.convert("RGBA")
            from PIL import ImageDraw
            at = pos(layer.get("at", ["m", "m"]))
            size = layer.get("size") or ["round(w*0.42)", "round(h*0.12)"]
            cw, ch = round(evaluate(size[0], v)), round(evaluate(size[1], v))
            radius = round(evaluate(layer.get("radius", "round(scale*0.02)"), v))
            panel = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
            pd = ImageDraw.Draw(panel)
            P.REC_OFF = (round(at[0]), round(at[1]))
            P.drect(pd, [0, 0, cw - 1, ch - 1], radius=radius,
                    fill=brand.color(layer.get("color", "white")) + (255,))
            items = layer.get("items") or []
            labels = [_ref(it.get("label") if isinstance(it, dict) else it, ctx) for it in items]
            glyphs = [(it.get("icon", "check") if isinstance(it, dict) else "check") for it in items]
            fs = round(evaluate(layer.get("font_size", "round(scale*0.024)"), v))
            font = P.ft(brand.fonts.spec(layer.get("font", "text")), fs)
            ic = brand.color(layer.get("icon_color", "primary"))
            tc = brand.color(layer.get("text_color", "ink"))
            pad = round(evaluate(layer.get("padding", "round(scale*0.02)"), v))
            r = fs * 0.62
            column = layer.get("layout", "row") == "column"
            n = max(1, len(labels))
            if column:
                cell_h = (ch - 2 * pad) / n
                for i, lab in enumerate(labels):
                    cy = pad + cell_h * (i + 0.5)
                    P.chip_icon(pd, pad + r, cy, r, ic, glyphs[i])
                    P.dtext(pd, (pad + 2 * r + fs * 0.5, cy), lab, font=font, fill=tc, anchor="lm")
            else:
                cell_w = (cw - 2 * pad) / n
                for i, lab in enumerate(labels):
                    cx = pad + cell_w * i
                    cy = ch / 2
                    P.chip_icon(pd, cx + r, cy, r, ic, glyphs[i])
                    P.dtext(pd, (cx + 2 * r + fs * 0.4, cy), lab, font=font, fill=tc, anchor="lm")
            P.REC_OFF = (0, 0)
            canvas.alpha_composite(panel, (round(at[0]), round(at[1])))
            trace["elements"].append({"i": li, "op": "card", "label": "Card",
                                      "box": (at[0], at[1], at[0] + cw, at[1] + ch)})

        elif op == "badge":
            canvas = canvas.convert("RGBA")
            from PIL import ImageDraw
            at = pos(layer.get("at", ["m", "m"]))
            d = round(evaluate(layer.get("size", "round(scale*0.16)"), v))
            ov = _aa_shape((d, d), brand.color(layer.get("color", "accent")), "ellipse")
            od = ImageDraw.Draw(ov)
            P.REC_OFF = (round(at[0]), round(at[1]))
            P._rec("ellipse", box=[0, 0, d, d], fill=brand.color(layer.get("color", "accent")))
            text = _ref(layer.get("ref"), ctx) or layer.get("text", "")
            sep = layer.get("separator", "\n")
            lines = [l.strip() for l in str(text).split(sep) if l.strip()] or [""]
            tc = brand.color(layer.get("text_color", "white"))
            fspec = brand.fonts.spec(layer.get("font", "text"))
            fs = round(evaluate(layer.get("font_size", "round(scale*0.03)"), v))
            while fs > 8:
                f = P.ft(fspec, fs)
                if max(f.getlength(l) for l in lines) <= d * 0.78 and len(lines) * fs * 1.1 <= d * 0.72:
                    break
                fs -= 1
            f = P.ft(fspec, fs)
            lead = fs * 1.1
            y = (d - lead * len(lines)) / 2 + fs * 0.82
            for l in lines:
                P.dtext(od, (d / 2, y), l, font=f, fill=tc, anchor="ms")
                y += lead
            P.REC_OFF = (0, 0)
            canvas.alpha_composite(ov, (round(at[0]), round(at[1])))
            trace["elements"].append({"i": li, "op": "badge", "label": str(text)[:48] or "Badge",
                                      "box": (at[0], at[1], at[0] + d, at[1] + d)})

        elif op == "pill":
            canvas = canvas.convert("RGBA")
            from PIL import ImageDraw
            at = pos(layer.get("at", ["m", "bottom"]))
            text = _ref(layer.get("ref", "cta"), ctx)
            arrow = layer.get("arrow", "→")
            label = f"{text}  {arrow}" if arrow else text
            fs = round(evaluate(layer.get("size", "round(scale*0.03)"), v))
            font = P.ft(brand.fonts.spec(layer.get("font", "text")), fs)
            pad_x, pad_y = round(fs * 0.95), round(fs * 0.6)
            pw = round(font.getlength(label) + 2 * pad_x)
            ph = round(fs + 2 * pad_y)
            ov = _aa_shape((pw, ph), brand.color(layer.get("color", "accent")), "pill")
            od = ImageDraw.Draw(ov)
            P.REC_OFF = (round(at[0]), round(at[1]))
            P._rec("rect", box=[0, 0, pw, ph], radius=ph / 2,
                   fill=brand.color(layer.get("color", "accent")))
            P.dtext(od, (pw / 2, ph / 2), label, font=font,
                    fill=brand.color(layer.get("text_color", "white")), anchor="mm")
            P.REC_OFF = (0, 0)
            canvas.alpha_composite(ov, (round(at[0]), round(at[1])))
            v["pill_x"], v["pill_w"] = at[0], pw
            trace["elements"].append({"i": li, "op": "pill", "label": str(label)[:48] or "Pill",
                                      "box": (at[0], at[1], at[0] + pw, at[1] + ph)})

        elif op == "marker":
            # anti-aliased rounded bar (e.g. the red marker left of the program name)
            canvas = canvas.convert("RGBA")
            at = pos(layer.get("at", ["m", "m"]))
            mw, mh = (max(1, round(evaluate(z, v))) for z in layer["size"])
            r = evaluate(layer.get("radius", 2), v)
            ss = 4
            mask = Image.new("L", (mw * ss, mh * ss), 0)
            from PIL import ImageDraw
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, mw * ss - 1, mh * ss - 1], radius=r * ss, fill=255)
            mask = mask.resize((mw, mh), Image.LANCZOS)
            ov = Image.new("RGBA", (mw, mh), tuple(brand.color(layer.get("color", "accent"))) + (0,))
            ov.putalpha(mask)
            P.REC_OFF = (round(at[0]), round(at[1]))
            P._rec("rect", box=[0, 0, mw, mh], radius=r,
                   fill=brand.color(layer.get("color", "accent")))
            P.REC_OFF = (0, 0)
            canvas.alpha_composite(ov, (round(at[0]), round(at[1])))
            trace["elements"].append({"i": li, "op": "marker", "label": "Marker", "box": (at[0], at[1], at[0] + mw, at[1] + mh)})

        elif op == "logo":
            if logo is None:
                continue
            src = P.ink_logo(logo, brand.color(layer.get("ink"), brand.palette.get("ink", (17, 24, 32)))) \
                if layer.get("ink") else logo
            small = P.sized_logo(src, round(geo["scale"] * layer.get("scale", brand.logo_scale)),
                                 canvas=(w, h) if layer.get("caps") else None)
            canvas = canvas.convert("RGBA")
            at = pos(layer.get("at", "bottom_right"))
            canvas.alpha_composite(small, (round(at[0]), round(at[1])))
            trace["elements"].append({"i": li, "op": "logo", "label": "Logo",
                                      "box": (at[0], at[1], at[0] + small.width, at[1] + small.height)})

        elif op == "text":
            canvas = canvas.convert("RGBA")
            at = pos(layer.get("at", ["m", "bottom"]))
            width = evaluate(layer.get("width", "w - 2*m"), v)
            max_h = evaluate(layer.get("max_h", "h*0.3"), v)
            size = evaluate(layer.get("size", "round(scale*0.105)"), v)
            style = brand.fonts.style(layer.get("style", "display"))
            for knob in ("underline", "accent_upper", "accent_scale"):
                if knob in layer:
                    style[knob] = layer[knob]
            style["nobreak"] = [c.get("text", []) for c in brand.compliance
                                if c.get("check") == "nobreak"]
            style["nobreak"] = [t for group in style["nobreak"] for t in
                                (group if isinstance(group, list) else [group])]
            text = _ref(layer.get("ref"), ctx)
            # "¦" = optional forced break: a newline, or a plain space on layers marked `flat`
            text = text.replace("¦", " " if evaluate(layer.get("flat", 0), v) else "\n")
            text = text.replace("§", " " if evaluate(layer.get("join", 0), v) else "\n")  # "§" = break unless `join`
            text_color = brand.color(layer.get("color", "white"))
            if layer.get("valign") == "top":
                # `at` y is the TOP of the block: measure on a scratch copy, then anchor the real draw
                box_top = at[1]
                rec_save = P.REC
                P.REC = None
                t0 = P.draw_copy(canvas.copy(), at[0], box_top + max_h, width, max_h, text, size,
                                 text_color, style, align=layer.get("align", "left"),
                                 accent=brand.color(layer.get("accent", "accent")),
                                 min_size=layer.get("min_size", 14), max_lines=int(evaluate(layer.get("max_lines", 4), v)),
                                 metrics={})
                P.REC = rec_save
                at = (at[0], box_top + (box_top + max_h - t0))
            v["text_bottom"] = at[1]
            region = (max(0, round(at[0])), max(0, round(at[1] - max_h)),
                      min(w, round(at[0] + width)), min(h, round(at[1])))
            under = None
            if region[2] > region[0] and region[3] > region[1]:
                import numpy as np
                under = tuple(int(c) for c in np.asarray(
                    canvas.convert("RGB").crop(region)).reshape(-1, 3).mean(axis=0))
            metrics = {}
            top = P.draw_copy(canvas, at[0], at[1], width, max_h, text, size,
                              text_color, style,
                              align=layer.get("align", "left"),
                              accent=brand.color(layer.get("accent", "accent")),
                              min_size=layer.get("min_size", 14), max_lines=int(evaluate(layer.get("max_lines", 4), v)),
                              metrics=metrics)
            trace["elements"].append({"i": li, "op": "text", "label": str(text)[:48] or "Text",
                                      "box": (at[0], top, at[0] + width, at[1]),
                                      "text": text, "color": text_color, "under": under,
                                      "size": metrics.get("size", size)})

        elif op == "kicker":
            canvas = canvas.convert("RGBA")
            at = pos(layer.get("at", ["m", "top"]))
            ktext = _ref(layer.get("ref"), ctx)
            ksize = evaluate(layer.get("size", "round(scale*0.026)"), v)
            P.kicker(canvas, at[0], at[1], ktext, ksize,
                     brand.fonts.spec(layer.get("font", "text")),
                     color=brand.color(layer.get("color", "white")),
                     accent=brand.color(layer.get("accent", "accent")),
                     anchor=layer.get("anchor", "l"), dot=layer.get("dot", True))
            kw = P.ft(brand.fonts.spec(layer.get("font", "text")), round(ksize)).getlength(str(ktext).upper()) + ksize
            trace["elements"].append({"i": li, "op": "kicker", "label": str(ktext)[:48] or "Kicker",
                                      "box": (at[0], at[1] - ksize, at[0] + kw, at[1] + ksize * 0.4)})

        elif op == "cta":
            canvas = canvas.convert("RGBA")
            at = pos(layer.get("at", ["m", "bottom"]))
            ctext = _ref(layer.get("ref", "cta"), ctx)
            csize = evaluate(layer.get("size", "round(scale*0.034)"), v)
            P.cta_text(canvas, at[0], at[1], csize, ctext, brand.fonts.spec(layer.get("font", "text")),
                       color=brand.color(layer.get("color", "white")),
                       accent=brand.color(layer.get("accent", "accent")),
                       align=layer.get("align", "l"), arrow=layer.get("arrow", "→"),
                       underline=layer.get("underline", True))
            cw = P.ft(brand.fonts.spec(layer.get("font", "text")), round(csize)).getlength(str(ctext)) + csize * 1.5
            trace["elements"].append({"i": li, "op": "cta", "label": str(ctext)[:48] or "CTA",
                                      "box": (at[0], at[1] - csize, at[0] + cw, at[1] + csize * 0.4)})

        elif op == "tracked":
            from PIL import ImageDraw
            canvas = canvas.convert("RGBA")
            at = pos(layer.get("at", ["m", "bottom"]))
            size = evaluate(layer.get("size", "round(scale*0.02)"), v)
            text = _ref(layer.get("ref"), ctx)
            if layer.get("upper", True):
                text = text.upper()
            font = P.ft(brand.fonts.spec(layer.get("font", "text")), size)
            track = evaluate(layer.get("track", "scale*0.004"), v)
            P.tracked(ImageDraw.Draw(canvas), at, text, font,
                      brand.color(layer.get("color", "white")),
                      track, layer.get("anchor", "l"))
            tw = sum(font.getlength(c) for c in text) + track * max(0, len(text) - 1)
            trace["elements"].append({"i": li, "op": "tracked", "label": str(text)[:48] or "Tracked",
                                      "box": (at[0], at[1] - size, at[0] + tw, at[1] + size * 0.3)})

        else:
            raise ValueError(f"unknown op in spec '{spec.get('id')}': {op}")

        if discard:
            canvas, trace = saved_canvas, saved_trace
            P.REC = saved_rec

    if solo and solo_f != 1:
        els = trace.get("elements") or []
        if els:
            cx = (min(e["box"][0] for e in els) + max(e["box"][2] for e in els)) / 2 / solo_k
            cy = (min(e["box"][1] for e in els) + max(e["box"][3] for e in els)) / 2 / solo_k
            scaled = canvas.resize((max(1, round(canvas.width * solo_f / solo_k)),
                                    max(1, round(canvas.height * solo_f / solo_k))), P.LANCZOS)
            out = Image.new("RGBA", (round(w / solo_k), round(h / solo_k)), (0, 0, 0, 0))
            out.paste(scaled, (round((1 - solo_f) * cx), round((1 - solo_f) * cy)), scaled)
            canvas = out

            def rb(b):
                return (cx + solo_f * (b[0] / solo_k - cx), cy + solo_f * (b[1] / solo_k - cy),
                        cx + solo_f * (b[2] / solo_k - cx), cy + solo_f * (b[3] / solo_k - cy))
            for e in els:
                e["box"] = rb(e["box"])
            for k in ("face_box", "photo_rect"):
                if trace.get(k):
                    trace[k] = rb(trace[k])
    return canvas.convert("RGBA") if (transparent or solo) else canvas.convert("RGB")


MOVABLE_OPS = {"text", "kicker", "cta", "tracked", "logo", "card", "badge", "pill", "marker"}


def _photo_unit(layers, i):
    """The layers that form one movable photo: the photo op(s), the effects targeting them
    and the paste that places them (a photo with `at` places itself). Several photo ops can
    feed one paste (per-format variants, one hidden) — they are a single unit."""
    unit = {i}
    if layers[i].get("at") is None:
        for j in range(i + 1, len(layers)):
            lj = layers[j]
            if lj.get("op") == "paste":
                unit.add(j)
                break
            if lj.get("target") == "photo" or lj.get("op") == "photo":
                unit.add(j)
    return unit


def movable_units(layers):
    """Exposed layer index -> the set of layer indices that move together with it."""
    units = {}
    for li, lj in enumerate(layers):
        op = lj.get("op")
        if op == "photo":
            u = _photo_unit(layers, li)
            key = li if lj.get("at") is not None else max(u)
            units[key] = units.get(key, set()) | u
        elif op in MOVABLE_OPS:
            units.setdefault(li, {li})
    return units


def _render_z(spec, brand, geo, photo, fx, logo, copy, extra, trace, transparent, move, pan, z, zoom=None, size=None):
    """Composite the movable elements in rank order over the base plate. Execution order
    stays the spec order (feedback vars like text_bottom keep working); only stacking changes."""
    layers, _ = _layers(spec, geo)
    units = movable_units(layers)
    z = z or {}
    skip = set().union(*units.values()) if units else set()
    kw = dict(photo=photo, fx=fx, logo=logo, copy=copy, extra=extra, move=move, pan=pan,
              zoom=zoom, size=size)
    bt = {}
    base = render(spec, brand, geo, trace=bt, transparent=transparent, skip=skip, **kw)
    canvas = base.convert("RGBA")
    tiles = []
    for key, unit in units.items():
        tr = {}
        tile = render(spec, brand, geo, trace=tr, only=unit, **kw)
        tiles.append((z.get(key, key), key, tile, tr))
    for _, _, tile, _ in sorted(tiles, key=lambda t: (t[0], t[1])):
        canvas.alpha_composite(tile)
    els = list(bt.get("elements") or [])
    for _, _, _, tr in tiles:
        els.extend(tr.get("elements") or [])
    trace.setdefault("elements", []).extend(sorted(els, key=lambda e: e["i"]))
    if bt.get("face"):
        trace["face"] = bt["face"]
    return canvas.convert("RGBA") if transparent else canvas.convert("RGB")


def _corner_at(corner, w, h, tw, th):
    x = 0 if "l" in corner else w - tw
    y = 0 if "t" in corner else h - th
    return (x, y)


def _record_face(trace, layer, at, pw, ph, fx):
    """Where the face landed on the canvas. In closeup the subject is placed on purpose
    at fx_at/face_at, so the box is known without detecting anything new."""
    if not layer:
        return
    fit = layer.get("fit", "cover")
    if fit == "closeup":
        cx = at[0] + layer.get("fx_at", 0.5) * pw
        cy = at[1] + layer.get("face_at", 0.38) * ph
    elif fit == "subject":
        cx = at[0] + layer.get("subject_at", 0.5) * pw
        cy = at[1] + 0.27 * ph
    else:
        cx, cy = at[0] + fx * pw, at[1] + 0.27 * ph
    trace["face_box"] = (cx - 0.11 * pw, cy - 0.12 * ph, cx + 0.11 * pw, cy + 0.14 * ph)
    trace["photo_rect"] = (at[0], at[1], at[0] + pw, at[1] + ph)