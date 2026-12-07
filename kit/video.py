"""Local video editing with imageio-ffmpeg's bundled ffmpeg (no system ffmpeg).

Covers the full package: trim by duration, reframe by aspect ratio aiming at the spec's
photo anchor (on wide, the photo's column — the text lives in the other one), brand
overlay reusing the declarative specs (render transparent), clip concat and burned-in
captions — automatic (faster-whisper, lazy) or manual. Captions become PIL PNGs overlaid
by time window, so they don't depend on ffmpeg's libass/fontconfig. The face prior comes
from the crop math (where the subject landed), same contract as render._record_face for
images — not from a fixed frame center.
"""

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone

import imageio_ffmpeg
from PIL import Image, ImageDraw

from . import compliance, formats, primitives as P, render

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

DEFAULT_VIDEO_FORMATS = ["meta_story", "tiktok_story", "meta_feed_square",
                         "meta_feed_portrait", "meta_landscape", "linkedin_feed",
                         "youtube_thumbnail"]

_ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]


def _run(args):
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y"] + args
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr.strip()[:500]}")
    return r


def probe(path):
    r = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, text=True)
    d = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", r.stderr)
    dur = (int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))) if d else 0.0
    m = re.search(r"Stream #\d+:\d+.*Video:.*?(\d{2,5})x(\d{2,5})", r.stderr)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return {"duration": dur, "w": w, "h": h}


def _even(n):
    return max(2, int(n) // 2 * 2)


def reframe_plan(sw, sh, w, h, fx, fy=0.4, tx=0.5, ty=0.4, zmax=2.2):
    """Crop window that takes the subject to (tx, ty) of the destination frame.
    If the target doesn't fit the window without zoom, zooms in up to zmax; returns the
    crop and where the subject actually landed (sx, sy) — the face prior comes from that."""
    tar = w / h
    if sw / sh > tar:
        ch, cw = sh, sh * tar
    else:
        cw, ch = sw, sw / tar
    z = 1.0
    while True:
        cw_z, ch_z = _even(cw / z), _even(ch / z)
        cx0, cy0 = fx * sw - tx * cw_z, fy * sh - ty * ch_z
        cx = min(max(0, round(cx0)), sw - cw_z)
        cy = min(max(0, round(cy0)), sh - ch_z)
        if (abs(cx0 - cx) < 1 and abs(cy0 - cy) < 1) or z >= zmax:
            break
        z = min(zmax, z + 0.1)
    sx, sy = (fx * sw - cx) / cw_z, (fy * sh - cy) / ch_z
    return cw_z, ch_z, cx, cy, sx, sy


def reframe_filter(sw, sh, w, h, fx=0.5, fy=0.4, tx=0.5, ty=0.4):
    cw, ch, cx, cy, _, _ = reframe_plan(sw, sh, w, h, fx, fy, tx, ty)
    return f"crop={cw}:{ch}:{cx}:{cy},scale={_even(w)}:{_even(h)}"


def _photo_anchor(spec, geo):
    """Horizontal column where the spec places the photo's face (fraction of the width) +
    the photo rectangle. Same contract as render._record_face: on wide the photo lives in
    one column and the text in the other — the video aims the subject at that column, not the center."""
    layers, vars_ = render._layers(spec, geo)
    v = dict(geo)
    v.update({"ratio": geo["h"] / geo["w"], "ar": geo["w"] / geo["h"],
              "pi": 3.141592653589793, "true": 1, "false": 0, "logo_w": 0, "logo_h": 0})
    for k, expr in vars_.items():
        v[k] = render.evaluate(expr, v)
    photo = None
    for layer in layers:
        if layer.get("op") == "photo":
            photo = layer
    if photo is None:
        return None
    at = [render.evaluate(a, v) for a in photo.get("at", [0, 0])]
    pw, ph = [render.evaluate(s, v) for s in photo.get("size", [geo["w"], geo["h"]])]
    ax = photo.get("fx_at", photo.get("subject_at", 0.5))
    return {"tx": (at[0] + ax * pw) / geo["w"], "pw": pw, "ph": ph}


def frame_at(src, t, dest):
    _run(["-ss", str(t), "-i", src, "-frames:v", "1", dest])
    return dest


def subject_fx(src):
    info = probe(src)
    with tempfile.TemporaryDirectory() as td:
        f = frame_at(src, info["duration"] / 2, os.path.join(td, "f.png"))
        return P.subject_center(Image.open(f).convert("RGB"))


def overlay_png(spec, brand, geo, copy, extra, logo, move=None, size=None, z=None):
    return render.render(spec, brand, geo, logo=logo, copy=copy, extra=extra,
                         transparent=True, move=move, size=size, z=z)


def clean_frame(src, geo, fx, fy=0.4, target=None, t=None, dest=None):
    """One reframed frame of the source WITHOUT overlay or captions — the video editor's
    base plate, the same crop window build_piece uses so handles land on the real frame."""
    info = probe(src)
    tx = target if target is not None else 0.5
    cw, ch, cx, cy, _, _ = reframe_plan(info["w"], info["h"], geo["w"], geo["h"], fx, fy, tx, fy)
    vf = f"crop={cw}:{ch}:{cx}:{cy},scale={_even(geo['w'])}:{_even(geo['h'])}"
    if t is None:
        t = info["duration"] / 2
    _run(["-ss", str(t), "-i", src, "-vf", vf, "-frames:v", "1", dest])
    return dest


def concat(paths, dst):
    """Concatenates clips of the SAME geometry/codec (copy, no re-encode)."""
    with tempfile.TemporaryDirectory() as td:
        lst = os.path.join(td, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for p in paths:
                f.write(f"file '{os.path.abspath(p)}'\n")
        _run(["-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", dst])
    return dst


def transcribe(src, model_size="tiny", language=None):
    """Automatic captions. Lazy: only imports/downloads the model when requested."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise RuntimeError("faster-whisper not installed; use manual captions or "
                           "pip install faster-whisper") from e
    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(src, language=language, vad_filter=True)
    return [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
            for s in segments if s.text.strip()]


def _caption_layout(text, geo, brand, f=1.0):
    w = geo["w"]
    size = round(geo["scale"] * 0.042 * f)
    font = P.ft(brand.fonts.spec("text"), size)
    d = ImageDraw.Draw(Image.new("RGBA", (2, 2)))
    max_w = w - 2 * geo["m"]
    words, lines, cur = text.split(), [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if d.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    lines = lines[-2:]
    lh = round(size * 1.3)
    box_h = lh * len(lines) + round(size * 0.6)
    y1 = geo["bottom"]
    return lines, font, size, lh, box_h, y1 - box_h, y1


def caption_box(text, geo, brand, f=1.0):
    """Pixel rect of the caption strip at its original position — the editor's handle box."""
    _, _, _, _, _, y0, y1 = _caption_layout(text, geo, brand, f)
    return (geo["m"], y0, geo["w"] - geo["m"], y1)


def caption_png(text, geo, brand, dx=0, dy=0, f=1.0):
    """Readable caption strip in the safe bottom area, over transparency.
    `dx/dy` shift the whole strip and `f` scales it — the video layout editor's offsets."""
    w, h = geo["w"], geo["h"]
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lines, font, size, lh, box_h, y0, y1 = _caption_layout(text, geo, brand, f)
    y1 += dy
    y0 += dy
    d.rectangle([geo["m"] + dx, y0, w - geo["m"] + dx, y1], fill=(10, 12, 14, 170))
    y = y0 + round(size * 0.3)
    for line in lines:
        tw = d.textlength(line, font=font)
        d.text(((w - tw) / 2 + dx, y), line, font=font, fill=(255, 255, 255, 255))
        y += lh
    return img


def overlay_geo(geo, has_captions):
    """With captions, raises `bottom`: since specs anchor copy/CTA at the base, everything
    moves above the caption strip, which occupies the true bottom. Without captions, geo unchanged."""
    if not has_captions:
        return geo
    return {**geo, "bottom": geo["bottom"] - round(geo["scale"] * 0.16)}


def build_piece(src, dst, geo, fx, duration, overlay, segments, brand, fy=0.4,
                target=None, face_size=None, cap_move=(0, 0), cap_f=1.0):
    """Pass 1: trim + reframe + brand overlay. Pass 2 (if any): captions.
    `target` = subject's horizontal column (fraction of the width), used on wide to put
    the subject in the photo's column and the text in the other. Returns (dst, face_box)."""
    info = probe(src)
    w, h = geo["w"], geo["h"]
    tx = target if target is not None else 0.5
    cw, ch, cx, cy, sx, sy = reframe_plan(info["w"], info["h"], w, h, fx, fy, tx, fy)
    vf = f"crop={cw}:{ch}:{cx}:{cy},scale={_even(w)}:{_even(h)}"
    with tempfile.TemporaryDirectory() as td:
        ov = os.path.join(td, "ov.png")
        overlay.save(ov)
        args = []
        if duration:
            args += ["-ss", "0", "-t", str(duration)]
        args += ["-i", src, "-i", ov,
                 "-filter_complex", f"[0:v]{vf}[b];[b][1:v]overlay=0:0[v]",
                 "-map", "[v]", "-map", "0:a?"] + _ENC + [dst]
        _run(args)
        if segments:
            _burn_captions(dst, dst, segments, geo, brand, td, cap_move, cap_f)
    pw, ph = face_size or (w, h)
    box = (sx * w - 0.11 * pw, sy * h - 0.12 * ph, sx * w + 0.11 * pw, sy * h + 0.14 * ph)
    return dst, box


def _burn_captions(src, dst, segments, geo, brand, td, cap_move=(0, 0), cap_f=1.0):
    inputs, chains, prev = [], [], "[0:v]"
    for i, seg in enumerate(segments, 1):
        png = os.path.join(td, f"cap{i}.png")
        caption_png(seg["text"], geo, brand, cap_move[0], cap_move[1], cap_f).save(png)
        inputs += ["-i", png]
        nxt = f"[v{i}]"
        chains.append(f"{prev}[{i}:v]overlay=0:0:enable='between(t,{seg['start']},{seg['end']})'{nxt}")
        prev = nxt
    tmp = dst + ".cap.mp4"
    _run(["-i", src] + inputs +
         ["-filter_complex", ";".join(chains), "-map", prev, "-map", "0:a?"] + _ENC + [tmp])
    os.replace(tmp, dst)


def resolve_source(camp, combo):
    from . import campaign as C
    cfg = camp.get("video") or {}
    root = camp["_root"]
    source = cfg.get("source")
    if cfg.get("concat"):
        master = os.path.join(root, "assets", "_concat.mp4")
        if not os.path.isfile(master):
            concat([p if os.path.isabs(p) else os.path.join(root, p) for p in cfg["concat"]], master)
        source = master
    rel = C.lookup(source, combo) if isinstance(source, dict) else source
    if not rel:
        return None
    return rel if os.path.isabs(rel) else os.path.join(root, rel)


def resolve_segments(camp, src, cache=None):
    cfg = camp.get("video") or {}
    mode = cfg.get("captions", "off")
    if mode == "auto":
        if cache is not None and src in cache:
            return cache[src]
        seg = transcribe(src, language=cfg.get("language"))
        if cache is not None:
            cache[src] = seg
        return seg
    if isinstance(mode, list):
        return mode
    return []


def copy_extra(camp, brand, combo, concept):
    from . import campaign as C
    copy = C.lookup(camp.get("copy") or {}, combo) or {}
    if isinstance(copy, str):
        copy = {"hook": copy}
    extra = {"program": copy.get("program", ""),
             "campus": copy.get("campus", camp.get("campus", "")),
             "cta": copy.get("cta", camp.get("cta", "Learn more")), "brand_name": brand.name}
    voice = copy.get(concept)
    merged = {**copy, **voice} if isinstance(voice, dict) else copy
    return merged, extra


def cap_index(spec, geo):
    """The captions block lives one index past the spec's layers: the editor moves and
    scales it like any element, while the burn always keeps it on top of the brand."""
    layers, _ = render._layers(spec, geo)
    return len(layers)


def style_split(pstyle, cap_i):
    mv = {int(k): v for k, v in (pstyle.get("move") or {}).items()}
    sz = {int(k): v for k, v in (pstyle.get("size") or {}).items()}
    zz = {int(k): v for k, v in (pstyle.get("z") or {}).items()}
    cm = mv.pop(cap_i, [0, 0])
    cf = sz.pop(cap_i, 1.0)
    zz.pop(cap_i, None)
    return mv, sz, zz, (cm[0], cm[1]), cf


def build_one(camp, brand, combo, concept, fmt, src, fx, segments, merged, extra, logo, dur):
    """One concept × format video piece: overlay (with the piece's saved layout), encode,
    poster, compliance and thumb. Shared by the batch run and the editor's re-render."""
    from . import campaign as C
    root = camp["_root"]
    out_dir = os.path.join(root, "out")
    spec = render.load_spec(C._spec_path(camp, concept))
    geo = formats.geometry(fmt, brand)
    geo_ov = overlay_geo(geo, bool(segments))
    name = C.piece_name(brand, camp, combo, concept, fmt)
    pstyle = C.piece_style(C.load_style(root, concept), name + "_video")
    cap_i = cap_index(spec, geo_ov)
    mv, sz, zz, cap_move, cap_f = style_split(pstyle, cap_i)
    ov = overlay_png(spec, brand, geo_ov, merged, extra, logo, move=mv, size=sz, z=zz)
    rel_out = os.path.join(concept, f"{name}.mp4")
    dest = os.path.join(out_dir, rel_out)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    anchor = _photo_anchor(spec, geo)
    _, face_box = build_piece(src, dest, geo, fx, dur, ov, segments, brand,
                              target=anchor["tx"] if anchor and geo["wide"] else None,
                              face_size=(anchor["pw"], anchor["ph"]) if anchor else None,
                              cap_move=cap_move, cap_f=cap_f)
    trace = {}
    render.render(spec, brand, geo_ov, logo=logo, copy=merged, extra=extra,
                  trace=trace, transparent=True, move=mv, size=sz, z=zz)
    trace["face_box"] = face_box
    with tempfile.TemporaryDirectory() as td:
        poster = frame_at(dest, (dur or probe(dest)["duration"]) / 2,
                          os.path.join(td, "p.png"))
        comp = Image.open(poster).convert("RGB").resize((geo["w"], geo["h"]))
        comp = Image.alpha_composite(comp.convert("RGBA"), ov).convert("RGB")
        findings = compliance.run(comp, trace, brand)
        thumb_dir = os.path.join(root, "review", "thumbs", concept)
        os.makedirs(thumb_dir, exist_ok=True)
        comp.resize((max(1, round(comp.width * 360 / comp.height)), 360),
                    P.LANCZOS).save(os.path.join(thumb_dir, f"{name}.video.png"))
    return {"id": f"{name}_video", "path": rel_out, "concept": concept, "format": fmt,
            "axes": combo, "kind": "video", "duration": dur or probe(dest)["duration"],
            "findings": findings,
            "status": "blocked" if compliance.blocked(findings) else "pending"}


def rebuild_piece(root, piece_id, touch=False):
    """Re-encode ONE video piece in place with its saved layout (and source override),
    keeping the approval/delivery fields — repositioning is not a re-approval."""
    from . import campaign as C
    camp = C.load_campaign(root)
    brand = C.brand_for(camp)
    state = C._read_state(root)
    piece = next((p for p in state.get("pieces") or [] if p.get("id") == piece_id), None)
    if piece is None or piece.get("kind") != "video":
        raise ValueError(piece_id)
    combo = piece.get("axes") or {}
    concept, fmt = piece["concept"], piece["format"]
    pstyle = C.piece_style(C.load_style(root, concept), piece_id)
    src = resolve_source(camp, combo)
    override = pstyle.get("video")
    if override:
        src = override if os.path.isabs(override) else os.path.join(root, override)
    if not src or not os.path.isfile(src):
        raise FileNotFoundError(f"video source not found: {src}")
    segments = resolve_segments(camp, src)
    merged, extra = copy_extra(camp, brand, combo, concept)
    durations = (camp.get("video") or {}).get("durations") or {}
    dur = durations.get(fmt) or durations.get("default")
    logo = Image.open(brand.logo_path).convert("RGBA") if brand.logo_path else None
    entry = build_one(camp, brand, combo, concept, fmt, src, subject_fx(src),
                      segments, merged, extra, logo, dur)
    for k in ("status", "delivered", "delivery_path", "note", "queued",
              "updated_by", "decided_at", "decided_by"):
        if k == "status" and piece.get("status") == "blocked":
            continue
        if k in piece:
            entry[k] = piece[k]
    if touch:
        entry["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif "updated_at" in piece:
        entry["updated_at"] = piece["updated_at"]
    state["pieces"] = [entry if p.get("id") == piece_id else p for p in state["pieces"]]
    state["blocked_count"] = sum(1 for p in state["pieces"] if p["status"] == "blocked")
    with open(os.path.join(root, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    C.sync_requests(root, state)
    return entry


def run(campaign):
    """Builds the video pieces (concepts × formats × axes) and merges into state.json."""
    from . import campaign as C
    cfg = campaign.get("video")
    if not cfg:
        return {"count": 0, "pieces": [], "note": "campaign has no video block"}
    brand = C.brand_for(campaign)
    root = campaign["_root"]
    names = [f for f in (cfg.get("formats") or DEFAULT_VIDEO_FORMATS) if f in formats.FORMATS]
    concepts = cfg.get("concepts") or campaign.get("concepts") or C.available_concepts()
    combos = C.expand_axes(brand, campaign)
    logo = Image.open(brand.logo_path).convert("RGBA") if brand.logo_path else None
    durations = cfg.get("durations") or {}

    pieces, blocked = [], []
    cap_cache = {}
    for combo in combos:
        src = resolve_source(campaign, combo)
        if not src:
            continue
        if not os.path.isfile(src):
            raise FileNotFoundError(f"video source not found: {src}")
        fx = subject_fx(src)
        segments = resolve_segments(campaign, src, cap_cache)
        for concept in concepts:
            merged, extra = copy_extra(campaign, brand, combo, concept)
            for fmt in names:
                dur = durations.get(fmt) or durations.get("default")
                entry = build_one(campaign, brand, combo, concept, fmt, src, fx,
                                  segments, merged, extra, logo, dur)
                if entry["status"] == "blocked":
                    blocked.append(entry)
                pieces.append(entry)

    state_path = os.path.join(root, "state.json")
    state = {"campaign": campaign.get("slug"), "brand": brand.id, "root": root,
             "formats": names, "concepts": concepts, "pieces": [], "blocked_count": 0,
             "font_warnings": {"missing": brand.fonts.missing, "substituted": brand.fonts.substituted}}
    if os.path.isfile(state_path):
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    state["pieces"] = [p for p in state.get("pieces", []) if p.get("kind") != "video"] + pieces
    state["blocked_count"] = sum(1 for p in state["pieces"] if p["status"] == "blocked")
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    return {"count": len(pieces), "blocked": len(blocked), "pieces": pieces,
            "concepts": concepts, "formats": names}