"""Campaign: structured briefing -> matrix of pieces in distinct folders.

The axes (product, region, audience, language) replace the hardcoded regions×programs:
the cartesian product and the file name come from brand.yaml, not from code.
"""

import base64
import copy
import hashlib
import io
import itertools
import json
import os
import glob
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from urllib.parse import quote

import yaml
from PIL import Image

from . import compliance, formats, i18n, onboard, primitives as P, render, rules
from .brand import Brand, load_brand

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(ROOT, "templates")
STYLES_DIR = "styles"


def load_campaign(path):
    if os.path.isdir(path):
        path = os.path.join(path, "campaign.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data["_root"] = os.path.dirname(os.path.abspath(path))
    return rules.apply(data, data["_root"], "campaign")


def brand_for(campaign, brands_dir=None):
    brands_dir = brands_dir or os.path.join(ROOT, "brands")
    brand = load_brand(os.path.join(brands_dir, campaign["brand"]))
    root = campaign.get("_root")
    return rules.brand_for(root, brand) if root else brand


def expand_axes(brand, campaign):
    """Cartesian product of the axes declared in the briefing (or the brand's, if omitted)."""
    declared = campaign.get("axes")
    if declared:
        names = list(declared)
        values = [declared[n] for n in names]
    else:
        specs = brand.axes
        names = [a["name"] for a in specs]
        values = [brand.axis_values(a) for a in specs]
    names = [n for n, v in zip(names, values) if v]
    values = [v for v in values if v]
    if not names:
        return [{}]
    return [dict(zip(names, combo)) for combo in itertools.product(*values)]


def lookup(mapping, combo):
    """Accepts a key by the whole combo ('BC|Course-02'), by a single value, or 'default'."""
    if not mapping:
        return None
    joined = "|".join(str(combo[k]) for k in sorted(combo))
    for key in (joined, *combo.values(), "default"):
        if key in mapping:
            return mapping[key]
    return None


def axis_suffix(combo):
    """'angle-urgency_locale-en' — the axes in a file-name-safe form ('' when there are none)."""
    return "_".join(f"{k}-{re.sub(r'[^A-Za-z0-9]+', '-', str(v)).strip('-')}"
                    for k, v in sorted((combo or {}).items()))


def piece_name(brand, campaign, combo, concept, format_name, n=1):
    axes = axis_suffix(combo)
    fields = {"slug": campaign.get("slug", "campaign"), "concept": concept,
              "size": formats.label(format_name), "format": format_name,
              "n": n, "V": f"V{n}", "brand": brand.id,
              "axes": f"_{axes}" if axes else "",
              "axis": axes,
              "locale": combo.get("locale", campaign.get("locale", brand.locale_default))}
    fields.update(combo)
    pattern = campaign.get("naming") or brand.naming
    return pattern.format_map(_Safe(fields))


def unique_name(name, combo, used):
    """A pattern that ignores the axes makes every variation resolve to the same file, so
    they silently overwrite each other. When that happens, append the axes (then a counter).
    """
    if name not in used:
        used.add(name)
        return name
    axes = axis_suffix(combo)
    cand = f"{name}_{axes}" if axes and axes not in name else name
    base, n = cand, 2
    while cand in used:
        cand = f"{base}_{n}"
        n += 1
    used.add(cand)
    return cand


class _Safe(dict):
    def __missing__(self, key):
        return key


def load_subject_overrides(campaign):
    """Replaces the hand-measured face table: intake/agent writes the center per file."""
    p = os.path.join(campaign["_root"], "assets", "subject.json")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return {}


def resolve_asset(campaign, combo, overrides):
    rel = lookup(campaign.get("assets"), combo)
    if not rel:
        return None, 0.5, None
    path = rel if os.path.isabs(rel) else os.path.join(campaign["_root"], rel)
    if not os.path.isfile(path):
        matches = glob.glob(path)
        if not matches:
            return None, 0.5, path
        path = sorted(matches)[0]
    base = os.path.basename(path)
    fx = overrides.get(base)
    img = Image.open(path).convert("RGB")
    if fx is None:
        fx = P.subject_center(img)
    return img, fx, path


def available_concepts():
    return sorted(os.path.splitext(os.path.basename(p))[0]
                  for p in glob.glob(os.path.join(TEMPLATES_DIR, "*.yaml")))


def _spec_path(campaign, concept):
    """The campaign spec wins over the global library: art direction comes from this
    campaign's briefing and references, not another brand's archive."""
    local = os.path.join(campaign["_root"], "templates", f"{concept}.yaml")
    return local if os.path.isfile(local) else os.path.join(TEMPLATES_DIR, f"{concept}.yaml")


def safe_concept(name):
    """A concept name usable as a file/folder name. Concepts are human-readable
    ("Same Skills, Legal Level"), so spaces, commas and accents are allowed; only path
    separators, traversal and control chars are refused. Membership in the campaign's
    known concepts is checked separately by the caller."""
    return (bool(name) and ".." not in name
            and not any(c in name for c in "/\\\0")
            and not any(ord(c) < 32 for c in name))


def style_path(root, concept):
    return os.path.join(root, STYLES_DIR, f"{concept}.yaml")


def load_style(root, concept):
    """Concept style override (palette/typography/note) written by the review.

    Empty if there is no adjustment. Render applies it per concept, so the adjustment
    holds for every piece of that concept and persists across the agent's next renders.
    """
    p = style_path(root, concept)
    if not os.path.isfile(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def save_style(root, concept, style):
    sp = style_path(root, concept)
    os.makedirs(os.path.dirname(sp), exist_ok=True)
    with open(sp, "w", encoding="utf-8") as f:
        yaml.safe_dump(style, f, allow_unicode=True, sort_keys=False)


def merge_style(root, concept, pal, typ, note, ids=()):
    """Write the review's adjustment. With ids: per-piece overrides under `pieces:`
    (only those pieces change on the next render). Without: concept-wide, and any
    per-piece overrides are cleared so the whole concept matches again."""
    style = load_style(root, concept)
    fields = {k: v for k, v in (("palette", pal), ("type", typ), ("note", note)) if v}
    if ids:
        pm = style.setdefault("pieces", {})
        for pid in ids:
            if fields:
                pm[pid] = dict(fields)
            else:
                pm.pop(pid, None)
        if not pm:
            style.pop("pieces", None)
    else:
        style.pop("pieces", None)
        for k in ("palette", "type", "note"):
            if k in fields:
                style[k] = fields[k]
            else:
                style.pop(k, None)
    save_style(root, concept, style)
    return style


def piece_style(style, piece_id):
    return (style.get("pieces") or {}).get(piece_id) or {}


def _read_state(root):
    p = os.path.join(root, "state.json")
    if not os.path.isfile(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def set_piece_move(root, piece_id, move, pan=None, z=None, zoom=None, size=None):
    """Persist per-piece element offsets (layer index -> [dx, dy]), photo internal pan
    (layer index -> [fx, fy] in -1..1), photo zoom (layer index -> factor 1..4), element
    resize (unit index -> factor 0.25..3) and stacking ranks (layer index -> int) from the
    layout editor. Empty maps clear the override. Stored under pieces[pid] so the next
    render of that piece applies them; the concept's other pieces are untouched."""
    piece = next((p for p in _read_state(root).get("pieces") or []
                  if p.get("id") == piece_id), None)
    if piece is None:
        raise ValueError(piece_id)
    concept = piece["concept"]
    style = load_style(root, concept)
    pm = style.setdefault("pieces", {}).setdefault(piece_id, {})
    if move:
        pm["move"] = {int(k): [round(float(v[0])), round(float(v[1]))] for k, v in move.items()}
    else:
        pm.pop("move", None)
    if pan:
        pm["pan"] = {int(k): [max(-1.0, min(1.0, float(v[0]))), max(-1.0, min(1.0, float(v[1])))]
                     for k, v in pan.items()}
    else:
        pm.pop("pan", None)
    if z:
        pm["z"] = {int(k): int(v) for k, v in z.items()}
    else:
        pm.pop("z", None)
    zm = {int(k): max(1.0, min(4.0, round(float(v), 3))) for k, v in (zoom or {}).items()
          if float(v) > 1.0005}
    if zm:
        pm["zoom"] = zm
    else:
        pm.pop("zoom", None)
    sz = {int(k): max(0.25, min(3.0, round(float(v), 3))) for k, v in (size or {}).items()
          if abs(float(v) - 1) > 0.0005}
    if sz:
        pm["size"] = sz
    else:
        pm.pop("size", None)
    if not pm:
        style["pieces"].pop(piece_id, None)
    if not style.get("pieces"):
        style.pop("pieces", None)
    save_style(root, concept, style)
    return concept


def piece_layout(root, piece_id, touch=False):
    """Re-render one piece in place and return its movable elements (layer index, op,
    label, pixel box) plus the current offsets — what the layout editor draws handles on.
    Approval status is preserved: repositioning is not a re-approval. `touch` stamps a
    fresh updated_at so the review grid's cache-busted image URL picks up the new PNG."""
    camp = load_campaign(root)
    brand = brand_for(camp)
    piece = next((p for p in _read_state(root).get("pieces") or []
                  if p.get("id") == piece_id), None)
    if piece is None:
        raise ValueError(piece_id)
    if piece.get("kind") == "video":
        from . import video
        video.rebuild_piece(root, piece_id, touch=touch)
        return piece_editor(root, piece_id)
    keep_keys = ["status", "delivered", "delivery_path", "note",
                 "updated_at", "updated_by", "decided_at"]
    if piece.get("status") == "blocked":
        keep_keys.remove("status")
    if touch:
        keep_keys.remove("updated_at")
    keep = {k: piece[k] for k in keep_keys if k in piece}
    traces = {}
    run(camp, brand, only_ids=[piece_id], traces=traces)
    state = _read_state(root)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for p in state.get("pieces") or []:
        if p.get("id") == piece_id:
            p.update(keep)
            if touch:
                p["updated_at"] = now
    with open(os.path.join(root, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    sync_requests(root, state)
    tr = traces.get(piece_id) or {}
    geo = formats.geometry(piece["format"], brand)
    pstyle = piece_style(load_style(root, piece["concept"]), piece_id)
    move = pstyle.get("move") or {}
    elements = [e for e in tr.get("elements") or [] if e.get("i") is not None]
    return {"id": piece_id, "concept": piece["concept"], "format": piece["format"],
            "w": geo["w"], "h": geo["h"], "path": piece["path"],
            "elements": elements, "move": move,
            "pan": pstyle.get("pan") or {}, "z": pstyle.get("z") or {},
            "zoom": pstyle.get("zoom") or {}, "size": pstyle.get("size") or {}}


PHOTO_EXT = (".png", ".jpg", ".jpeg", ".webp")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".m4v")


def set_piece_photo(root, piece_id, rel):
    """Per-piece background override (path relative to the campaign root): the photo for
    image pieces, the source clip for video pieces. Empty restores the mapped default."""
    piece = next((p for p in _read_state(root).get("pieces") or []
                  if p.get("id") == piece_id), None)
    if piece is None:
        raise ValueError(piece_id)
    is_vid = piece.get("kind") == "video"
    key = "video" if is_vid else "photo"
    exts = VIDEO_EXT if is_vid else PHOTO_EXT
    if rel:
        rel = str(rel).replace("\\", "/")
        full = os.path.realpath(os.path.join(root, rel))
        if (not full.startswith(os.path.realpath(root) + os.sep)
                or not os.path.isfile(full)
                or os.path.splitext(full)[1].lower() not in exts):
            raise ValueError(rel)
    concept = piece["concept"]
    style = load_style(root, concept)
    pm = style.setdefault("pieces", {}).setdefault(piece_id, {})
    if rel:
        pm[key] = rel
    else:
        pm.pop(key, None)
        if not pm:
            style["pieces"].pop(piece_id, None)
        if not style.get("pieces"):
            style.pop("pieces", None)
    save_style(root, concept, style)
    return concept


def piece_photos(root):
    """Background candidates: every photo the campaign maps (axes + per concept) plus
    approved generated assets — the pool the editor's background picker shows."""
    camp = load_campaign(root)
    rels = []
    mappings = [camp.get("assets") or {}]
    mappings += list((camp.get("assets_by_concept") or {}).values())
    for m in mappings:
        for rel in m.values():
            if not isinstance(rel, str):
                continue
            path = rel if os.path.isabs(rel) else os.path.join(root, rel)
            hits = [path] if os.path.isfile(path) else sorted(glob.glob(path))
            for hit in hits:
                if os.path.splitext(hit)[1].lower() in PHOTO_EXT:
                    rels.append(os.path.relpath(hit, root))
    from . import assets as _assets
    for a in _assets.load(root).get("assets") or []:
        if a.get("status") == "approved" and a.get("kind", "image") == "image":
            if os.path.splitext(a["path"])[1].lower() in PHOTO_EXT:
                rels.append(a["path"])
    out, seen = [], set()
    for rel in rels:
        rel = rel.replace("\\", "/")
        if rel not in seen:
            seen.add(rel)
            out.append({"path": rel, "name": os.path.basename(rel)})
    return out


def piece_videos(root):
    """Source-video candidates for the video editor's background picker: every generated
    video asset plus the clips the campaign's video block maps, each with a small poster."""
    from . import video
    camp = load_campaign(root)
    rels = []
    src = (camp.get("video") or {}).get("source")
    if isinstance(src, str):
        rels.append(src)
    elif isinstance(src, dict):
        rels += [v for v in src.values() if isinstance(v, str)]
    for p in (camp.get("video") or {}).get("concat") or []:
        rels.append(p)
    for p in sorted(glob.glob(os.path.join(root, "assets", "*"))):
        if os.path.splitext(p)[1].lower() in VIDEO_EXT:
            rels.append(os.path.relpath(p, root).replace("\\", "/"))
    for a in assets_manifest_videos(root):
        rels.append(a)
    out, seen = [], set()
    for rel in rels:
        rel = str(rel).replace("\\", "/")
        full = rel if os.path.isabs(rel) else os.path.join(root, rel)
        if rel in seen or not os.path.isfile(full):
            continue
        seen.add(rel)
        out.append({"path": rel, "name": os.path.basename(rel),
                    "thumb": video_thumb(root, full)})
    return out


def assets_manifest_videos(root):
    from . import assets
    return [a["path"] for a in assets.load(root).get("assets", [])
            if a.get("kind") == "video"]


def video_thumb(root, full):
    """Cached 160px poster of a source clip, so the picker shows frames, not broken imgs."""
    from . import video
    key = hashlib.sha1(f"{full}:{os.path.getmtime(full)}:{os.path.getsize(full)}"
                       .encode()).hexdigest()[:16]
    d = os.path.join(root, "review", "layout", "_vt")
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, key + ".png")
    if not os.path.isfile(dest):
        with tempfile.TemporaryDirectory() as td:
            f = video.frame_at(full, video.probe(full)["duration"] / 2,
                               os.path.join(td, "f.png"))
            im = Image.open(f).convert("RGB")
            im.resize((max(1, round(im.width * 160 / im.height)), 160),
                      Image.LANCZOS).save(dest)
    return "/img?path=" + quote(os.path.relpath(dest, root).replace("\\", "/"), safe="")


def video_editor(root, camp, brand, piece, parts="all", move=None, pan=None, z=None,
                 zoom=None, size=None):
    """Layout-editor assets for a VIDEO piece: base plate = one reframed frame without
    overlay/captions; cutouts = the brand overlay's movable layers plus the captions block
    as one extra element (index cap_i) that moves and scales like the others; preview =
    frame + overlay + captions with the offsets applied. Same contract as piece_editor."""
    from . import video
    pid = piece["id"]
    concept, fmt = piece["concept"], piece["format"]
    pstyle = piece_style(load_style(root, concept), pid)
    combo = piece.get("axes") or {}
    src = video.resolve_source(camp, combo)
    override = pstyle.get("video")
    if override:
        src = override if os.path.isabs(override) else os.path.join(root, override)
    if not src or not os.path.isfile(src):
        raise ValueError(pid)
    segments = video.resolve_segments(camp, src)
    spec = render.load_spec(_spec_path(camp, concept))
    geo = formats.geometry(fmt, brand)
    geo_ov = video.overlay_geo(geo, bool(segments))
    cap_i = video.cap_index(spec, geo_ov)
    logo = Image.open(brand.logo_path).convert("RGBA") if brand.logo_path else None
    merged, extra = video.copy_extra(camp, brand, combo, concept)
    fx = video.subject_fx(src)
    anchor = video._photo_anchor(spec, geo)
    target = anchor["tx"] if anchor and geo["wide"] else None
    d = os.path.join(root, "review", "layout", pid)
    os.makedirs(d, exist_ok=True)
    sp, st = _spec_path(camp, concept), style_path(root, concept)
    cap_cfg = (camp.get("video") or {}).get("captions", "off")
    sig = [os.path.getmtime(p) if os.path.isfile(p) else 0 for p in (sp, st, src)]
    sig += [override or "", json.dumps(cap_cfg, sort_keys=True), "veditor1"]
    meta_p = os.path.join(d, "meta.json")
    meta = {}
    if os.path.isfile(meta_p):
        with open(meta_p, encoding="utf-8") as f:
            meta = json.load(f)
    sample = None
    if segments:
        mid = (piece.get("duration") or 5) / 2
        sample = next((s for s in segments if s["start"] <= mid <= s["end"]), segments[0])
    if parts == "preview" and meta.get("sig") == sig and meta.get("elements") is not None:
        elements = meta["elements"]
    else:
        video.clean_frame(src, geo, fx, target=target, dest=os.path.join(d, "base.png"))
        tr = {}
        render.render(spec, brand, geo_ov, logo=logo, copy=merged, extra=extra,
                      transparent=True, trace=tr)
        movable = [e for e in tr.get("elements") or [] if e.get("i") is not None]
        units = render.movable_units(render._layers(spec, geo_ov)[0])
        for e in movable:
            units.setdefault(e["i"], {e["i"]})
        elements = []
        for e in movable:
            tr2 = {}
            img = render.render(spec, brand, geo_ov, logo=logo, copy=merged, extra=extra,
                                transparent=True, only=units[e["i"]], trace=tr2)
            img.save(os.path.join(d, f"el-{e['i']}.png"), "PNG")
            elements.append({"i": e["i"], "op": e["op"], "label": e["label"],
                             "box": (tr2.get("elements") or [e])[0]["box"]})
        if sample:
            box = video.caption_box(sample["text"], geo_ov, brand)
            video.caption_png(sample["text"], geo_ov, brand).save(
                os.path.join(d, f"el-{cap_i}.png"), "PNG")
            elements.append({"i": cap_i, "op": "captions",
                             "label": i18n.t("rv.js.ed.captions"), "box": box,
                             "fixed": True})
        with open(meta_p, "w", encoding="utf-8") as f:
            json.dump({"sig": sig, "elements": elements}, f)
    eff_move = (pstyle.get("move") or {}) if move is None else move
    eff_z = (pstyle.get("z") or {}) if z is None else z
    eff_size = (pstyle.get("size") or {}) if size is None else size
    key = hashlib.sha1(json.dumps([sig, eff_move, eff_z, eff_size],
                                  sort_keys=True).encode()).hexdigest()[:16]
    zc = os.path.join(d, "zc")
    os.makedirs(zc, exist_ok=True)
    cp = os.path.join(zc, key + ".png")
    if not os.path.isfile(cp):
        mv, sz, zz, cm, cf = video.style_split(
            {**pstyle, "move": eff_move, "z": eff_z, "size": eff_size}, cap_i)
        ov = video.overlay_png(spec, brand, geo_ov, merged, extra, logo,
                               move=mv, size=sz, z=zz)
        comp = Image.open(os.path.join(d, "base.png")).convert("RGBA")
        comp = Image.alpha_composite(comp, ov)
        if sample:
            comp = Image.alpha_composite(
                comp, video.caption_png(sample["text"], geo_ov, brand, cm[0], cm[1], cf))
        comp.convert("RGB").save(cp, "PNG")
    v = int(datetime.now(timezone.utc).timestamp() * 1000)

    def url(name):
        return "/img?path=" + quote(f"review/layout/{pid}/{name}", safe="") + f"&v={v}"

    cur = override or os.path.relpath(src, root).replace("\\", "/")
    return {"id": pid, "concept": concept, "format": fmt, "w": geo["w"], "h": geo["h"],
            "path": piece["path"], "kind": "video", "cap_i": cap_i,
            "captions": bool(segments),
            "move": pstyle.get("move") or {}, "pan": {}, "z": pstyle.get("z") or {},
            "zoom": {}, "size": pstyle.get("size") or {},
            "base": url("base.png"), "preview": url("zc/" + key + ".png"),
            "elements": [{**e, "src": url(f"el-{e['i']}.png")} for e in elements],
            "photos": piece_videos(root), "photo": cur, "photoOverride": override or "",
            "motion": "/img?path=" + quote("out/" + piece["path"], safe="") + f"&v={v}"}


def piece_editor(root, piece_id, parts="all", move=None, pan=None, z=None, zoom=None, size=None):
    """Layout-editor assets: a base plate without the movable layers, one transparent
    cutout per movable element at its original position, and the flattened preview with
    offsets applied. `parts="preview"` re-renders only the preview (cutouts don't depend
    on offsets); `move`/`pan`/`z`/`zoom`/`size` override the saved overrides for an unsaved
    preview. The photo `view` geometry is always at zoom 1 — the editor scales it live."""
    camp = load_campaign(root)
    brand = brand_for(camp)
    piece = next((p for p in _read_state(root).get("pieces") or []
                  if p.get("id") == piece_id), None)
    if piece is None:
        raise ValueError(piece_id)
    if piece.get("kind") == "video":
        return video_editor(root, camp, brand, piece, parts, move, pan, z, zoom, size)
    cap = {}
    run(camp, brand, only_ids=[piece_id], dry=True,
        on_render=lambda name, img, trace, ctx: cap.update(img=img, trace=trace, ctx=ctx))
    if not cap:
        raise ValueError(piece_id)
    ctx = cap["ctx"]
    geo = ctx["geo"]
    layers, _ = render._layers(ctx["spec"], geo)
    movable = [e for e in cap["trace"].get("elements") or [] if e.get("i") is not None]
    units = render.movable_units(layers)
    for e in movable:
        units.setdefault(e["i"], {e["i"]})
    skip = set().union(*units.values()) if units else set()
    d = os.path.join(root, "review", "layout", piece_id)
    os.makedirs(d, exist_ok=True)
    kw = dict(photo=ctx["photo"], fx=ctx["fx"], logo=ctx["logo"], copy=ctx["copy"],
              extra=ctx["extra"])
    pstyle = piece_style(load_style(root, piece["concept"]), piece_id)
    saved_pan = pstyle.get("pan") or {}
    saved_z = pstyle.get("z") or {}
    saved_zoom = pstyle.get("zoom") or {}
    saved_size = pstyle.get("size") or {}
    sp = _spec_path(camp, piece["concept"])
    st = style_path(root, piece["concept"])
    pp = ctx["photo_path"] or ""
    sig = [os.path.getmtime(p) if os.path.isfile(p) else 0 for p in (sp, st, pp)]
    sig += [pstyle.get("photo") or "", pp, "editor3"]
    meta_p = os.path.join(d, "meta.json")
    meta = {}
    if os.path.isfile(meta_p):
        with open(meta_p, encoding="utf-8") as f:
            meta = json.load(f)
    if parts == "preview" and meta.get("sig") == sig and meta.get("elements") is not None:
        elements = meta["elements"]
    else:
        shutil.rmtree(os.path.join(d, "zc"), ignore_errors=True)
        base = render.render(ctx["spec"], ctx["brand"], geo, skip=skip, pan=saved_pan,
                             zoom=saved_zoom, size=saved_size, **kw)
        base.save(os.path.join(d, "base.png"), "PNG")
        elements = []
        for e in movable:
            tr = {}
            img = render.render(ctx["spec"], ctx["brand"], geo, trace=tr,
                                only=units[e["i"]], pan=saved_pan, zoom=saved_zoom,
                                size=saved_size, **kw)
            img.save(os.path.join(d, f"el-{e['i']}.png"), "PNG")
            box = (tr.get("elements") or [e])[0]["box"]
            el = {"i": e["i"], "op": e["op"], "label": e["label"], "box": box}
            if e["op"] == "photo":
                view = _photo_view(ctx, layers, units[e["i"]], saved_size.get(e["i"], 1))
                if view:
                    el["slack"] = view["slack"]
                    el["view"] = view
                    if pp:
                        el["psrc"] = "/img?path=" + quote(
                            os.path.relpath(pp, root).replace("\\", "/"), safe="")
            elements.append(el)
        with open(meta_p, "w", encoding="utf-8") as f:
            json.dump({"sig": sig, "elements": elements}, f)
    eff_move = (pstyle.get("move") or {}) if move is None else move
    eff_pan = saved_pan if pan is None else pan
    eff_z = saved_z if z is None else z
    eff_zoom = saved_zoom if zoom is None else zoom
    eff_size = saved_size if size is None else size
    key = hashlib.sha1(json.dumps([sig, eff_move, eff_pan, eff_z, eff_zoom, eff_size],
                                  sort_keys=True).encode()).hexdigest()[:16]
    zc = os.path.join(d, "zc")
    os.makedirs(zc, exist_ok=True)
    cp = os.path.join(zc, key + ".png")
    if not os.path.isfile(cp):
        prev = render.render(ctx["spec"], ctx["brand"], geo, move=eff_move,
                             pan=eff_pan, z=eff_z or None, zoom=eff_zoom or None,
                             size=eff_size or None, **kw)
        prev.save(cp, "PNG")
    v = int(datetime.now(timezone.utc).timestamp() * 1000)

    def url(name):
        return "/img?path=" + quote(f"review/layout/{piece_id}/{name}", safe="") + f"&v={v}"

    cur = pstyle.get("photo") or (os.path.relpath(pp, root).replace("\\", "/") if pp else "")
    return {"id": piece_id, "concept": piece["concept"], "format": piece["format"],
            "w": geo["w"], "h": geo["h"], "path": piece["path"], "move": pstyle.get("move") or {},
            "pan": saved_pan, "z": saved_z, "zoom": saved_zoom, "size": saved_size,
            "base": url("base.png"), "preview": url("zc/" + key + ".png"),
            "elements": [{**e, "src": url(f"el-{e['i']}.png")} for e in elements],
            "photos": piece_photos(root), "photo": cur,
            "photoOverride": pstyle.get("photo") or ""}


def piece_svg(root, piece_id, move=None, pan=None, z=None, zoom=None, size=None):
    """Vector download of one piece in the given editor state (saved overrides when an
    argument is None). Text and shapes are true vector; photo/logo and the base plate
    are embedded rasters; brand fonts travel inside the file."""
    from . import vector
    camp = load_campaign(root)
    brand = brand_for(camp)
    piece = next((p for p in _read_state(root).get("pieces") or []
                  if p.get("id") == piece_id), None)
    if piece is None:
        raise ValueError(piece_id)
    if piece.get("kind") == "video":
        from . import video
        concept = piece["concept"]
        pstyle = piece_style(load_style(root, concept), piece_id)
        spec = render.load_spec(_spec_path(camp, concept))
        geo = formats.geometry(piece["format"], brand)
        segments = video.resolve_segments(camp, video.resolve_source(camp, piece.get("axes") or {}))
        geo_ov = video.overlay_geo(geo, bool(segments))
        cap_i = video.cap_index(spec, geo_ov)
        mv, sz, zz, _, _ = video.style_split(
            {**pstyle, "move": (pstyle.get("move") or {}) if move is None else move,
             "z": (pstyle.get("z") or {}) if z is None else z,
             "size": (pstyle.get("size") or {}) if size is None else size}, cap_i)
        merged, extra = video.copy_extra(camp, brand, piece.get("axes") or {}, concept)
        logo = Image.open(brand.logo_path).convert("RGBA") if brand.logo_path else None
        ov = video.overlay_png(spec, brand, geo_ov, merged, extra, logo,
                               move=mv, size=sz, z=zz)
        buf = io.BytesIO()
        ov.save(buf, "PNG")
        return {"id": piece_id, "w": geo["w"], "h": geo["h"], "kind": "video",
                "overlay": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}
    cap = {}
    run(camp, brand, only_ids=[piece_id], dry=True,
        on_render=lambda name, img, trace, ctx: cap.update(img=img, trace=trace, ctx=ctx))
    if not cap:
        raise ValueError(piece_id)
    ctx = cap["ctx"]
    pstyle = piece_style(load_style(root, piece["concept"]), piece_id)
    saved_size = pstyle.get("size") or {}
    svg = vector.build(ctx["spec"], ctx["brand"], ctx["geo"], photo=ctx["photo"], fx=ctx["fx"],
                       logo=ctx["logo"], copy=ctx["copy"], extra=ctx["extra"],
                       move=(pstyle.get("move") or {}) if move is None else move,
                       pan=(pstyle.get("pan") or {}) if pan is None else pan,
                       z=(pstyle.get("z") or {}) if z is None else z,
                       zoom=(pstyle.get("zoom") or {}) if zoom is None else zoom,
                       size=saved_size if size is None else size,
                       saved_size=saved_size)
    return {"id": piece_id, "w": ctx["geo"]["w"], "h": ctx["geo"]["h"], "svg": svg}


def _photo_view(ctx, layers, unit, f=1.0):
    """Crop geometry of the active photo of a unit, in frame pixels: the scaled source
    size (full), the unpanned crop origin (org) and the pan slack per axis (slack).
    `f` is the saved resize factor of the unit — the frame itself grows by it."""
    geo = ctx["geo"]
    brand = ctx["brand"]
    logo_w = logo_h = 0
    if ctx["logo"] is not None:
        small = P.sized_logo(ctx["logo"], round(geo["scale"] * brand.logo_scale))
        logo_w, logo_h = small.width, small.height
    ex = ctx["extra"]
    v = {"w": geo["w"], "h": geo["h"], "scale": geo["scale"], "m": geo["m"], "top": geo["top"],
         "bottom": geo["bottom"], "logo_w": logo_w, "logo_h": logo_h,
         "ratio": geo["h"] / geo["w"], "ar": geo["w"] / geo["h"],
         "pi": 3.141592653589793, "true": 1, "false": 0,
         "zoom45": float(ex.get("zoom45", 1) or 1), "ybias45": float(ex.get("ybias45", 0) or 0),
         "ybias": float(ex.get("ybias", 0) or 0)}
    _, spec_vars = render._layers(ctx["spec"], geo)
    for name, expr in spec_vars.items():
        v[name] = render.evaluate(expr, v)
    img = ctx["photo"]
    fx = ctx["fx"]
    for li in sorted(unit):
        lj = layers[li]
        if lj.get("op") != "photo":
            continue
        if lj.get("hide") is not None and render.evaluate(lj["hide"], v):
            continue
        size = lj.get("size") or [v["w"], v["h"]]
        pw, ph = round(render.evaluate(size[0], v) * f), round(render.evaluate(size[1], v) * f)
        fit = lj.get("fit", "cover")
        if fit == "closeup":
            ch = img.height * lj.get("zoom", 0.74)
            cw = ch * pw / ph
            if cw > img.width:
                cw, ch = img.width, img.width * ph / pw
            k = pw / cw
            ox = min(max(fx * img.width - lj.get("fx_at", 0.5) * cw, 0), img.width - cw)
            oy = min(max(lj.get("face_y", 0.27) * img.height - lj.get("face_at", 0.38) * ch, 0),
                     img.height - ch)
            return {"full": [round(img.width * k), round(img.height * k)],
                    "org": [round(ox * k), round(oy * k)],
                    "slack": [max(0, round((img.width - cw) * k)),
                              max(0, round((img.height - ch) * k))]}
        ratio = max(pw / img.width, ph / img.height)
        if fit == "subject":
            ratio *= max(1.0, render.evaluate(lj.get("zoom_s", 1), v))
        sw, sh = round(img.width * ratio), round(img.height * ratio)
        if fit == "subject":
            ox = max(0, min(round(fx * sw - lj.get("subject_at", 0.5) * pw), sw - pw))
            oy = max(0, min(round((sh - ph) * render.evaluate(lj.get("y_bias", 0.15), v)), sh - ph))
        else:
            ox, oy = (sw - pw) // 2, (sh - ph) // 2
        return {"full": [sw, sh], "org": [ox, oy],
                "slack": [max(0, sw - pw), max(0, sh - ph)]}
    return None


MAX_REF = 15 * 1024 * 1024
REF_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf")


def refs_dir(root, concept):
    return os.path.join(root, STYLES_DIR, concept, "refs")


def list_refs(root, concept):
    d = refs_dir(root, concept)
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def _set_refs(root, concept):
    style = load_style(root, concept)
    names = list_refs(root, concept)
    if names:
        style["refs"] = names
    else:
        style.pop("refs", None)
    save_style(root, concept, style)


def add_ref(root, concept, name, data, exts=REF_EXT):
    """Save a reference attached in the review under styles/<concept>/refs/ and list it."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", os.path.basename(name or "").strip()).strip("-.")
    if not base:
        base = "reference"
    if not base.lower().endswith(exts) or len(data) > MAX_REF:
        raise ValueError(base)
    d = refs_dir(root, concept)
    os.makedirs(d, exist_ok=True)
    stem, ext = os.path.splitext(base)
    saved, n = base, 1
    while os.path.isfile(os.path.join(d, saved)):
        saved, n = f"{stem}-{n}{ext}", n + 1
    with open(os.path.join(d, saved), "wb") as f:
        f.write(data)
    _set_refs(root, concept)
    return saved


def drop_ref(root, concept, name):
    path = os.path.join(refs_dir(root, concept), os.path.basename(name or ""))
    if not os.path.isfile(path):
        return False
    os.remove(path)
    _set_refs(root, concept)
    return True


def styled_brand(brand, style):
    """Brand with the concept's palette/typography merged over the base brand."""
    if not style:
        return brand
    data = copy.deepcopy(brand.data)
    pal = style.get("palette") or {}
    if pal:
        data.setdefault("palette", {}).update(pal)
    typ = style.get("type") or {}
    if typ:
        data.setdefault("type", {}).update(typ)
    return Brand(data, brand.root)


def run(campaign, brand=None, only_concepts=None, only_formats=None, limit=None, dry=False,
        only_ids=None, traces=None, on_render=None):
    """Render the whole matrix. Returns the state the local UI consumes.

    `only_ids` restricts to the exact piece(s) — used in step 6 for the agent to recreate
    only rejected/redo ones. Previous decisions (approved/delivered) are preserved in the
    merge; re-rendered pieces go back to `pending` for a new review.
    """
    brand = brand or brand_for(campaign)
    root = campaign["_root"]
    out_dir = os.path.join(root, "out")
    names, unknown = formats.resolve_formats(campaign.get("channels", []), campaign.get("formats", []))
    if unknown:
        raise ValueError(f"Unknown format/channel: {', '.join(unknown)}")
    if only_formats:
        names = [n for n in names if n in only_formats]
    concepts = only_concepts or campaign.get("concepts") or available_concepts()
    specs = {c: render.load_spec(_spec_path(campaign, c)) for c in concepts}
    cstyles = {c: load_style(root, c) for c in concepts}
    cbrands = {c: styled_brand(brand, cstyles[c]) for c in concepts}
    pbrands = []

    combos = expand_axes(brand, campaign)
    overrides = load_subject_overrides(campaign)
    logo = Image.open(brand.logo_path).convert("RGBA") if brand.logo_path else None
    copy_map = campaign.get("copy") or {}

    pieces = []
    used_names = set()
    for combo in combos:
        photo, fx, asset_path = resolve_asset(campaign, combo, overrides)
        copy = lookup(copy_map, combo) or {}
        if isinstance(copy, str):
            copy = {"hook": copy}
        extra = {"program": copy.get("program") or lookup(campaign.get("labels"), combo) or "",
                 "campus": copy.get("campus", campaign.get("campus", "")),
                 "cta": copy.get("cta", campaign.get("cta", "Learn more")),
                 "brand_name": brand.name,
                 "ybias": overrides.get((os.path.basename(asset_path) if asset_path else "") + "@ybias", 0),
                 "ybias45": overrides.get((os.path.basename(asset_path) if asset_path else "") + "@ybias45", 0),
                 "zoom45": overrides.get((os.path.basename(asset_path) if asset_path else "") + "@zoom45", 1)}
        for concept in concepts:
            spec = specs[concept]
            c_photo, c_fx, c_path = photo, fx, asset_path
            by_concept = (campaign.get("assets_by_concept") or {}).get(concept)
            if by_concept:  # foto própria deste conceito (vence a foto do eixo)
                c_photo, c_fx, c_path = resolve_asset({**campaign, "assets": by_concept}, combo, overrides)
            if spec.get("needs_photo") and c_photo is None:
                continue
            voice = copy.get(concept)
            merged = {**copy, **voice} if isinstance(voice, dict) else copy
            if not merged.get("hook"):
                print(f"  no copy.hook for {concept} in {combo or 'campaign'} — concept skipped")
                continue
            for fmt in names:
                name = unique_name(piece_name(brand, campaign, combo, concept, fmt),
                                   combo, used_names)
                if only_ids and name not in only_ids:
                    continue
                geo = formats.geometry(fmt, brand)
                if geo["tight"] and spec.get("needs_photo") and "tight" not in (spec.get("variants") or {}):
                    continue
                trace = {}
                pstyle = piece_style(cstyles[concept], name)
                ov_photo = pstyle.get("photo")
                if ov_photo:
                    pp = os.path.join(root, ov_photo)
                    if os.path.isfile(pp):
                        c_photo = Image.open(pp).convert("RGB")
                        c_path = pp
                        c_fx = overrides.get(os.path.basename(pp))
                        if c_fx is None:
                            c_fx = P.subject_center(c_photo)
                cb = styled_brand(cbrands[concept], pstyle)
                if pstyle:
                    pbrands.append(cb)
                r_photo, r_fx, r_path = c_photo, c_fx, c_path
                if c_path and geo["h"] / geo["w"] > 1.5:
                    # tall formats (9:16) may ship their own, vertically extended photo
                    stem, ext = os.path.splitext(c_path)
                    alt = f"{stem}_story{ext}"
                    if os.path.isfile(alt):
                        r_photo = Image.open(alt).convert("RGB")
                        r_fx = overrides.get(os.path.basename(alt), c_fx)
                        r_path = alt
                img = render.render(spec, cb, geo, photo=r_photo, fx=r_fx, logo=logo,
                                    copy=merged, extra=extra, trace=trace,
                                    move=pstyle.get("move"), pan=pstyle.get("pan"),
                                    z=pstyle.get("z"), zoom=pstyle.get("zoom"),
                                    size=pstyle.get("size"))
                if traces is not None:
                    traces[name] = trace
                if on_render is not None:
                    on_render(name, img, trace,
                              {"spec": spec, "brand": cb, "geo": geo, "photo": r_photo,
                               "fx": r_fx, "photo_path": r_path, "logo": logo,
                               "copy": merged, "extra": extra, "move": pstyle.get("move")})
                findings = compliance.run(img, trace, cb)
                rel = os.path.join(concept, f"{name}.png")
                entry = {"id": name, "path": rel, "concept": concept, "format": fmt,
                         "axes": combo, "asset": os.path.basename(c_path) if c_path else None,
                         "subject_fx": round(c_fx, 4), "findings": findings,
                         "status": "blocked" if compliance.blocked(findings) else "pending"}
                if not dry:
                    dest = os.path.join(out_dir, rel)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    img.save(dest, "PNG", optimize=True)
                    thumb_dir = os.path.join(root, "review", "thumbs", concept)
                    os.makedirs(thumb_dir, exist_ok=True)
                    img.resize((max(1, round(img.width * 360 / img.height)), 360),
                               P.LANCZOS).save(os.path.join(thumb_dir, f"{name}.png"))
                pieces.append(entry)
                if limit and len(pieces) >= limit:
                    break
            if limit and len(pieces) >= limit:
                break
        if limit and len(pieces) >= limit:
            break

    if not dry:
        pieces = _merge_prior(root, pieces)
        _sheets(root, out_dir, pieces)
    for cb in list(cbrands.values()) + pbrands:
        for m in cb.fonts.missing:
            if m not in brand.fonts.missing:
                brand.fonts.missing.append(m)
        for s in cb.fonts.substituted:
            if s not in brand.fonts.substituted:
                brand.fonts.substituted.append(s)
    state = {"campaign": campaign.get("slug"), "brand": brand.id, "root": root,
             "formats": names, "concepts": concepts, "pieces": pieces,
             "blocked_count": sum(1 for p in pieces if p.get("status") == "blocked"),
             "font_warnings": {"missing": brand.fonts.missing, "substituted": brand.fonts.substituted}}
    if not dry:
        with open(os.path.join(root, "state.json"), "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        sync_requests(root, state)
    return state


def _merge_prior(root, pieces):
    """Preserve review decisions when re-rendering (step 6).

    Approved/delivered stay approved; pieces outside the re-rendered set are kept intact;
    re-rendered ones (recreated rejected/redo) go back to pending without `note`/`queued`,
    for a new review on the same page.
    """
    prior_path = os.path.join(root, "state.json")
    if not os.path.isfile(prior_path):
        return pieces
    with open(prior_path, encoding="utf-8") as f:
        prior = {p["id"]: p for p in json.load(f).get("pieces", [])}
    rendered = {p["id"] for p in pieces}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for p in pieces:
        old = prior.get(p["id"])
        if old and old.get("status") == "approved":
            p["status"] = "approved"
            if old.get("delivered"):
                p["delivered"] = True
            if old.get("delivery_path"):
                p["delivery_path"] = old["delivery_path"]
        elif old and old.get("status") in ("rejected", "redo"):
            p["updated_at"] = now
    for pid, old in prior.items():
        if pid not in rendered:
            pieces.append(old)
    return pieces


def desktop_dir():
    """The user's Desktop (macOS/Windows/Linux), honoring redirection.

    `KIT_DESKTOP_DIR` overrides (tests and non-standard setups). On Windows the Desktop
    may live in OneDrive; on Linux XDG may point to a localized name.
    """
    override = os.environ.get("KIT_DESKTOP_DIR")
    if override:
        return os.path.expanduser(override)
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                val = os.path.expandvars(winreg.QueryValueEx(k, "Desktop")[0])
            if os.path.isdir(val):
                return val
        except OSError:
            pass
    else:
        xdg = os.path.join(home, ".config", "user-dirs.dirs")
        if os.path.isfile(xdg):
            with open(xdg, encoding="utf-8") as f:
                for line in f:
                    if line.startswith("XDG_DESKTOP_DIR="):
                        val = line.split("=", 1)[1].strip().strip('"').replace("$HOME", home)
                        if os.path.isdir(val):
                            return val
                        break
    return os.path.join(home, "Desktop")


def delivery_dir(root):
    """Delivery folder on the Desktop: ~/Desktop/Campaign Kit/<campaign>/.

    Outside the kit's working folder on purpose: the user finds the final files straight
    on the Desktop. Nothing in the kit reads these files back (merge and PPC use
    `state.json`/`out/`), so moving the delivery here does not break regeneration.
    """
    camp = load_campaign(root)
    name = _slug(camp.get("slug") or os.path.basename(os.path.abspath(root)))
    return os.path.join(desktop_dir(), "Campaign Kit", name)


def pending_batch(state):
    """What the agent must do NOW: every piece still rejected (recreate) or redo (with note)."""
    out = []
    for p in state.get("pieces") or []:
        st = p.get("status")
        if st not in ("rejected", "redo"):
            continue
        out.append({"stage": "pieces", "id": p["id"], "concept": p["concept"],
                    "format": p["format"],
                    "axes": p.get("axes", {}), "path": p["path"],
                    "kind": p.get("kind", "image"), "asset": p.get("asset"),
                    "asset_job": os.path.splitext(p["asset"])[0] if p.get("asset") else None,
                    "reason": "redo" if st == "redo" else "rejected",
                    "note": p.get("note", ""), "marked_at": p.get("decided_at", "")})
    return out


def sync_requests(root, state=None):
    """Keep `requests.json` a derived view of the marked pieces — the agent's work queue.

    Written on every review poll and after every render, so it appears the moment the user
    marks a redo (no need to press Continue) and empties itself when the agent re-renders
    those pieces back to pending. Only rewritten when the content actually changed.
    """
    if state is None:
        path = os.path.join(root, "state.json")
        if not os.path.isfile(path):
            return []
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    batch = pending_batch(state)
    req = os.path.join(root, "requests.json")
    prior = None
    if os.path.isfile(req):
        try:
            with open(req, encoding="utf-8") as f:
                prior = json.load(f)
        except (OSError, ValueError):
            prior = None
    if prior != batch:
        with open(req, "w", encoding="utf-8") as f:
            json.dump(batch, f, indent=2, ensure_ascii=False)
    return batch


def restart(root):
    """The Restart button: stop queued work and clear working output, back to zero.

    Goes: renders (out/, review/), piece decisions, style adjustments and refs (styles/),
    both work queues and the asset decisions (the files and their cost manifest stay).
    Stays: briefing, uploads, templates, campaign.json, generated asset files and the
    delivery folder on the Desktop.
    """
    from . import assets
    for d in ("out", "review", STYLES_DIR):
        p = os.path.join(root, d)
        if os.path.isdir(p):
            shutil.rmtree(p)
    for f in ("requests.json", "ready.json",  # ready.json: legacy pre-2.14 auto-signal
              "provider_alarm.json",
              os.path.join(assets.DIR, "state.json"),
              os.path.join(assets.DIR, "requests.json")):
        p = os.path.join(root, f)
        if os.path.isfile(p):
            os.remove(p)
    sp = os.path.join(root, "state.json")
    if os.path.isfile(sp):
        with open(sp, encoding="utf-8") as f:
            state = json.load(f)
        state["pieces"] = []
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)


def wait_batch(root, timeout=0, interval=2.0):
    """Block until there is work, then return the batch (the agent's hook for BOTH stages).

    One trigger for the whole loop: marked assets (`assets/requests.json`, regenerate with the
    provider) and marked pieces (`requests.json`, re-render). A rule proposal the user answered
    in the alarm comes back here too (`stage: rules`), so the agreed override gets re-rendered.
    When nothing is marked but every generated asset is approved and no piece has been rendered
    yet, it returns a single `all_approved` item — that is the signal to run `render` (logos,
    overlays, copy, compliance). `timeout` 0 = wait forever. Returns [] on timeout.
    """
    from . import assets as approval
    import time
    deadline = time.time() + timeout if timeout else None
    while True:
        batch = approval.sync_requests(root) + sync_requests(root)
        if batch:
            return batch
        decided = rules.take_decisions(root)
        if decided:
            return [{"stage": "rules", "reason": p["status"], "id": p["id"], "scope": p["scope"],
                     "target": p["target"], "value": p["value"], "affected": p.get("affected")}
                    for p in decided]
        ok, total = approval.all_approved(root)
        if ok and not os.path.isfile(os.path.join(root, "state.json")):
            return [{"stage": "assets", "reason": "all_approved", "id": None, "count": total}]
        if deadline is not None and time.time() >= deadline:
            return []
        time.sleep(interval)


def deliver(root):
    """Step 7 — the Continue button: exports approved pieces and queues recreation/redo.

    Local and immediate: copies approved pieces from `out/` to the delivery folder on the
    Desktop (`~/Desktop/Campaign Kit/<campaign>/<concept>/`) and marks `delivered`. Rejected
    (recreate) and redo (with the note) become a batch in `requests.json` — regeneration
    belongs to the agent (render is deterministic; the UI never calls MCP). The agent
    recreates/redoes, runs `render --ids` and the review updates itself. With approved
    pieces exported, it also generates the PPC bulk-upload sheets (Meta + Google) in `ppc/`
    inside the same delivery folder.

    Gated: while any piece is still rejected/redo (the agent is working on it), nothing
    exports — all changes must be done first. Returns {"locked": n} in that case.
    """
    with open(os.path.join(root, "state.json"), encoding="utf-8") as f:
        state = json.load(f)
    delivery = delivery_dir(root)
    batch = sync_requests(root, state)
    if batch:
        return {"locked": len(batch), "exported": 0, "regen": 0, "exported_ids": [],
                "delivery_dir": delivery, "requests_path": "requests.json", "batch": batch,
                "ppc": None}
    os.makedirs(delivery, exist_ok=True)
    exported = []
    for p in state["pieces"]:
        if p.get("status") == "approved":
            src = os.path.join(root, "out", p["path"])
            if os.path.isfile(src):
                dest = os.path.join(delivery, p["concept"], os.path.basename(p["path"]))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(src, dest)
                p["delivered"] = True
                p["delivery_path"] = dest
                exported.append(p["id"])
    with open(os.path.join(root, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    sync_requests(root, state)
    ppc_summary = None
    if exported:
        from . import ppc
        ppc_summary = ppc.export(root)
    return {"exported": len(exported), "regen": len(batch), "exported_ids": exported,
            "delivery_dir": delivery, "requests_path": "requests.json", "batch": batch,
            "ppc": ppc_summary}


def _sheets(root, out_dir, pieces):
    by_key = {}
    for p in pieces:
        axis = "|".join(str(v) for v in p["axes"].values())
        by_key.setdefault((p["concept"], axis), []).append(p)
    review = os.path.join(root, "review")
    os.makedirs(review, exist_ok=True)
    for (concept, axis), group in by_key.items():
        paths = [os.path.join(out_dir, p["path"]) for p in group
                 if os.path.isfile(os.path.join(out_dir, p["path"]))]
        if paths:
            suffix = f"_{_slug(axis)}" if axis else ""
            P.contact_sheet(paths, os.path.join(review, f"sheet_{_slug(concept)}{suffix}.png"), cols=4)


def _slug(text):
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in str(text)).strip("-")[:80]