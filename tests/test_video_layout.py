"""The video layout editor: the captions block is a movable/scalable element beside the
brand overlay's layers, the base plate is a clean reframed frame, and re-rendering a video
piece applies the saved layout without touching its approval status."""

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import imageio_ffmpeg
import yaml

from kit import campaign, formats, ui, video

SPEC = {
    "id": "demo", "needs_photo": False,
    "layers": [
        {"op": "paper", "color": "paper"},
        {"op": "kicker", "ref": "program", "at": ["m", "top"],
         "size": "round(scale*0.03)", "color": "ink"},
        {"op": "text", "ref": "copy.hook", "at": ["m", "h*0.5"], "width": "w-2*m",
         "max_h": "h*0.3", "size": "round(scale*0.08)", "color": "ink"},
        {"op": "logo", "ink": "ink", "at": ["w-m-logo_w", "bottom-logo_h"], "scale": 0.2},
    ],
}
CAPTIONS = [{"start": 0.0, "end": 1.0, "text": "Hello captions world"}]


def make_clip(path, color="0x0E5A6B"):
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    import subprocess
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"gradients=s=320x320:d=1:r=15:c0={color}:c1=0x102A36:speed=0.05",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                    "-pix_fmt", "yuv420p", path], check=True)


def build_campaign(root, captions=True):
    os.makedirs(os.path.join(root, "templates"), exist_ok=True)
    os.makedirs(os.path.join(root, "assets"), exist_ok=True)
    with open(os.path.join(root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(SPEC, f)
    make_clip(os.path.join(root, "assets", "clip.mp4"))
    cfg = {"brand": "acme", "slug": "vdemo", "concepts": ["demo"], "axes": {"angle": []},
           "cta": "Book a demo",
           "copy": {"default": {"hook": "Hello [world]", "program": "Acme"}},
           "video": {"source": "assets/clip.mp4", "formats": ["meta_feed_square"],
                     "concepts": ["demo"], "durations": {"default": 1},
                     "captions": CAPTIONS if captions else "off"}}
    with open(os.path.join(root, "campaign.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    camp = campaign.load_campaign(root)
    res = video.run(camp)
    return res["pieces"][0]["id"]


class VideoLayoutTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-vlayout-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.pid = build_campaign(self.root)
        self.brand = campaign.brand_for(campaign.load_campaign(self.root))

    def _geo(self):
        return formats.geometry("meta_feed_square", self.brand)

    def test_editor_lists_overlay_layers_and_captions(self):
        lay = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(lay["kind"], "video")
        ops = {e["op"] for e in lay["elements"]}
        self.assertTrue({"kicker", "text", "logo", "captions"} <= ops)
        cap = next(e for e in lay["elements"] if e["op"] == "captions")
        self.assertEqual(cap["i"], lay["cap_i"])
        self.assertTrue(cap["fixed"])
        self.assertEqual(len(cap["box"]), 4)
        d = os.path.join(self.root, "review", "layout", self.pid)
        self.assertTrue(os.path.isfile(os.path.join(d, "base.png")))
        self.assertTrue(os.path.isfile(os.path.join(d, f"el-{lay['cap_i']}.png")))
        self.assertTrue(lay["motion"].startswith("/img?path=out%2F"))
        self.assertTrue(lay["captions"])

    def test_caption_offset_and_scale_move_the_strip(self):
        geo = self._geo()
        text = CAPTIONS[0]["text"]
        box = video.caption_box(text, geo, self.brand)
        base = video.caption_png(text, geo, self.brand).getbbox()
        self.assertEqual(base[1], box[1])
        shifted = video.caption_png(text, geo, self.brand, 0, -40).getbbox()
        self.assertEqual(shifted[1], box[1] - 40)
        bigger = video.caption_png(text, geo, self.brand, 0, 0, 1.5).getbbox()
        self.assertGreater(bigger[3] - bigger[1], base[3] - base[1])

    def test_move_persists_and_changes_preview(self):
        lay0 = campaign.piece_editor(self.root, self.pid)
        cap_i = lay0["cap_i"]
        logo_i = next(e["i"] for e in lay0["elements"] if e["op"] == "logo")
        campaign.set_piece_move(self.root, self.pid, {cap_i: [0, -60], logo_i: [12, 0]})
        lay1 = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(lay1["move"][cap_i], [0, -60])
        self.assertNotEqual(lay0["preview"], lay1["preview"])

    def test_rebuild_keeps_approval_and_applies_layout(self):
        sp = os.path.join(self.root, "state.json")
        with open(sp, encoding="utf-8") as f:
            state = json.load(f)
        for p in state["pieces"]:
            if p["id"] == self.pid:
                p["status"] = "approved"
                p["delivered"] = True
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        lay = campaign.piece_editor(self.root, self.pid)
        campaign.set_piece_move(self.root, self.pid, {lay["cap_i"]: [0, -60]})
        mp4 = os.path.join(self.root, "out", lay["path"])
        before = os.path.getmtime(mp4)
        entry = video.rebuild_piece(self.root, self.pid, touch=True)
        self.assertEqual(entry["status"], "approved")
        self.assertTrue(entry["delivered"])
        self.assertIn("updated_at", entry)
        self.assertGreater(os.path.getmtime(mp4), before)
        with open(sp, encoding="utf-8") as f:
            kept = next(p for p in json.load(f)["pieces"] if p["id"] == self.pid)
        self.assertEqual(kept["status"], "approved")

    def test_source_override_swaps_the_clip(self):
        make_clip(os.path.join(self.root, "assets", "clip2.mp4"), color="0xF2A65A")
        campaign.set_piece_photo(self.root, self.pid, "assets/clip2.mp4")
        lay = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(lay["photoOverride"], "assets/clip2.mp4")
        self.assertEqual(lay["photo"], "assets/clip2.mp4")
        paths = {p["path"] for p in lay["photos"]}
        self.assertIn("assets/clip2.mp4", paths)
        self.assertTrue(all(p.get("thumb") for p in lay["photos"]))
        campaign.set_piece_photo(self.root, self.pid, "")
        self.assertEqual(campaign.piece_editor(self.root, self.pid)["photoOverride"], "")

    def test_svg_endpoint_returns_overlay_png_for_video(self):
        out = campaign.piece_svg(self.root, self.pid)
        self.assertEqual(out["kind"], "video")
        self.assertTrue(out["overlay"].startswith("data:image/png;base64,"))

    def test_no_captions_means_no_caption_element(self):
        root = tempfile.mkdtemp(prefix="ck-vlayout-nocap-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        pid = build_campaign(root, captions=False)
        lay = campaign.piece_editor(root, pid)
        self.assertFalse(lay["captions"])
        self.assertNotIn("captions", {e["op"] for e in lay["elements"]})

    def test_auto_blocked_is_rederived_on_render(self):
        root = tempfile.mkdtemp(prefix="ck-vlayout-unblock-")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        pid = build_campaign(root, captions=False)
        lay = campaign.piece_editor(root, pid)
        ti = next(e["i"] for e in lay["elements"] if e["op"] == "text")
        campaign.set_piece_move(root, pid, {ti: [0, -260]})
        sp = os.path.join(root, "state.json")
        with open(sp, encoding="utf-8") as f:
            state = json.load(f)
        state["pieces"][0]["status"] = "blocked"
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        entry = video.rebuild_piece(root, pid)
        self.assertEqual(entry["findings"], [])
        self.assertEqual(entry["status"], "pending")


class VideoLayoutEndpointTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-vlayout-http-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.pid = build_campaign(self.root)
        ui.Handler.mode = "review"
        ui.Handler.root = self.root
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _post(self, path, payload):
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_layout_preview_render_and_photo(self):
        code, lay = self._post("/piece-layout", {"id": self.pid})
        self.assertEqual(code, 200)
        self.assertEqual(lay["kind"], "video")
        cap_i = lay["cap_i"]
        code, prev = self._post("/piece-preview", {"id": self.pid, "move": {str(cap_i): [0, -50]}})
        self.assertEqual(code, 200)
        self.assertNotEqual(prev["preview"], lay["preview"])
        sp = os.path.join(self.root, "state.json")
        with open(sp, encoding="utf-8") as f:
            state = json.load(f)
        state["pieces"][0]["status"] = "approved"
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        code, out = self._post("/piece-render", {"id": self.pid, "move": {str(cap_i): [0, -50]}})
        self.assertEqual(code, 200)
        with open(sp, encoding="utf-8") as f:
            kept = json.load(f)["pieces"][0]
        self.assertEqual(kept["status"], "approved")
        self.assertEqual(out["move"][str(cap_i)], [0, -50])
        code, _ = self._post("/piece-photo", {"id": self.pid, "photo": "assets/clip.mp4"})
        self.assertEqual(code, 200)
        code, _ = self._post("/piece-photo", {"id": self.pid, "photo": "assets/nope.png"})
        self.assertEqual(code, 400)

    def test_unknown_piece_and_bad_move(self):
        code, _ = self._post("/piece-layout", {"id": "nope"})
        self.assertEqual(code, 400)
        code, _ = self._post("/piece-preview", {"id": self.pid, "move": {"x": [0, 0]}})
        self.assertEqual(code, 400)