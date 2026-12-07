"""The per-piece layout editor: render applies a layer-index offset, piece_layout exposes
the movable elements with their pixel boxes, and set_piece_move persists the drag so the
next re-render keeps it — without changing the piece's approval status."""

import json
import os
import shutil
import tempfile
import unittest

import yaml

from kit import campaign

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
CAMPAIGN = {"brand": "acme", "slug": "demo", "channels": ["meta"], "concepts": ["demo"],
            "axes": {}, "cta": "Book a demo",
            "copy": {"default": {"hook": "Hello [world]", "program": "Acme"}}}


class LayoutEditorTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-layout-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(SPEC, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump(CAMPAIGN, f)
        camp = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(camp)
        state = campaign.run(camp, self.brand)
        self.pid = state["pieces"][0]["id"]
        self.status = state["pieces"][0]["status"]

    def _el(self, lay, op):
        return next(e for e in lay["elements"] if e["op"] == op)

    def test_layout_lists_movable_elements(self):
        lay = campaign.piece_layout(self.root, self.pid)
        ops = {e["op"] for e in lay["elements"]}
        self.assertTrue({"kicker", "text", "logo"} <= ops)
        for e in lay["elements"]:
            self.assertIsInstance(e["i"], int)
            self.assertEqual(len(e["box"]), 4)
        self.assertEqual(lay["w"], 1080)

    def test_move_offsets_element_and_persists(self):
        before = self._el(campaign.piece_layout(self.root, self.pid), "text")
        ti = before["i"]
        campaign.set_piece_move(self.root, self.pid, {ti: [40, -25]})
        after = self._el(campaign.piece_layout(self.root, self.pid), "text")
        self.assertEqual(after["box"][0], before["box"][0] + 40)
        self.assertEqual(after["box"][1], before["box"][1] - 25)
        self.assertEqual(after["box"][2], before["box"][2] + 40)
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["move"], {ti: [40, -25]})
        piece = next(p for p in campaign._read_state(self.root)["pieces"] if p["id"] == self.pid)
        self.assertEqual(piece["status"], self.status)

    def test_reset_clears_override(self):
        lay = campaign.piece_layout(self.root, self.pid)
        ti = self._el(lay, "logo")["i"]
        orig = self._el(lay, "logo")["box"]
        campaign.set_piece_move(self.root, self.pid, {ti: [30, 30]})
        campaign.set_piece_move(self.root, self.pid, {})
        back = self._el(campaign.piece_layout(self.root, self.pid), "logo")["box"]
        self.assertEqual(tuple(back), tuple(orig))
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn(self.pid, style.get("pieces") or {})

    def test_unknown_piece_raises(self):
        with self.assertRaises(ValueError):
            campaign.piece_layout(self.root, "nope")
        with self.assertRaises(ValueError):
            campaign.set_piece_move(self.root, "nope", {0: [1, 1]})


PHOTO_SPEC = {
    "id": "demo", "needs_photo": True,
    "layers": [
        {"op": "paper", "color": "paper"},
        {"op": "photo", "size": ["w", "h"]},
        {"op": "grade", "target": "photo", "vignette": 0.3, "grain": 0},
        {"op": "paste", "at": [0, 0]},
        {"op": "text", "ref": "copy.hook", "at": ["m", "h*0.5"], "width": "w-2*m",
         "max_h": "h*0.3", "size": "round(scale*0.08)", "color": "white"},
    ],
}


class LayoutEditorPhotoTest(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-layout-photo-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        Image.new("RGB", (64, 64), (200, 30, 30)).save(os.path.join(self.root, "assets", "a.png"))
        Image.new("RGB", (64, 64), (30, 30, 200)).save(os.path.join(self.root, "assets", "b.png"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(PHOTO_SPEC, f)
        camp = {**CAMPAIGN, "assets": {"default": "assets/a.png"}}
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump(camp, f)
        c = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(c)
        state = campaign.run(c, self.brand)
        self.pid = state["pieces"][0]["id"]

    def _photo_el(self, lay):
        return next(e for e in lay["elements"] if e["op"] == "photo")

    def test_photo_is_movable_and_cutout_exists(self):
        ed = campaign.piece_editor(self.root, self.pid)
        el = self._photo_el(ed)
        self.assertEqual(el["i"], 3)  # the paste layer places the graded photo
        d = os.path.join(self.root, "review", "layout", self.pid)
        for name in ("base.png", f"el-{el['i']}.png"):
            self.assertTrue(os.path.isfile(os.path.join(d, name)), name)
        from urllib.parse import unquote
        prev_rel = unquote(ed["preview"].split("path=")[1].split("&")[0])
        self.assertTrue(os.path.isfile(os.path.join(self.root, prev_rel)))
        from PIL import Image
        base = Image.open(os.path.join(d, "base.png"))
        prev = Image.open(os.path.join(self.root, prev_rel))
        solo = Image.open(os.path.join(d, f"el-{el['i']}.png"))
        self.assertEqual(solo.mode, "RGBA")
        self.assertNotEqual(base.getpixel((540, 540)), prev.getpixel((540, 540)))
        self.assertEqual(solo.getpixel((540, 540))[3], 255)
        self.assertEqual(base.getpixel((540, 540))[3] if base.mode == "RGBA" else 255, 255)

    def test_photo_move_shifts_box(self):
        before = self._photo_el(campaign.piece_layout(self.root, self.pid))["box"]
        campaign.set_piece_move(self.root, self.pid, {3: [30, 20]})
        after = self._photo_el(campaign.piece_layout(self.root, self.pid))["box"]
        self.assertEqual(after[0], before[0] + 30)
        self.assertEqual(after[1], before[1] + 20)

    def test_editor_boxes_ignore_saved_move(self):
        orig = self._photo_el(campaign.piece_editor(self.root, self.pid))["box"]
        campaign.set_piece_move(self.root, self.pid, {3: [30, 20]})
        ed = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(tuple(self._photo_el(ed)["box"]), tuple(orig))
        self.assertEqual(ed["move"], {3: [30, 20]})

    def test_background_override_and_pool(self):
        ed = campaign.piece_editor(self.root, self.pid)
        self.assertIn("assets/a.png", [p["path"] for p in ed["photos"]])
        self.assertEqual(ed["photo"], "assets/a.png")
        self.assertEqual(ed["photoOverride"], "")
        campaign.set_piece_photo(self.root, self.pid, "assets/b.png")
        camp = campaign.load_campaign(self.root)
        state = campaign.run(camp, self.brand, only_ids=[self.pid])
        piece = next(p for p in state["pieces"] if p["id"] == self.pid)
        self.assertEqual(piece["asset"], "b.png")
        ed = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(ed["photoOverride"], "assets/b.png")
        campaign.set_piece_photo(self.root, self.pid, "")
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn(self.pid, style.get("pieces") or {})

    def test_unsaved_preview_does_not_persist(self):
        campaign.piece_editor(self.root, self.pid, parts="preview", move={4: [60, 0]})
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("move", (style.get("pieces") or {}).get(self.pid, {}))

    def test_photo_override_rejects_traversal_and_unknown(self):
        with self.assertRaises(ValueError):
            campaign.set_piece_photo(self.root, self.pid, "../evil.png")
        with self.assertRaises(ValueError):
            campaign.set_piece_photo(self.root, "nope", "assets/a.png")


FEEDBACK_SPEC = {
    "id": "demo", "needs_photo": False,
    "layers": [
        {"op": "paper", "color": "paper"},
        {"op": "text", "ref": "copy.hook", "at": ["m", "h*0.5"], "width": "w-2*m",
         "max_h": "h*0.3", "size": "round(scale*0.08)", "color": "ink"},
        {"op": "kicker", "ref": "program", "at": ["m", "text_bottom + 20"],
         "size": "round(scale*0.03)", "color": "ink"},
        {"op": "pill", "at": ["m", "h*0.8"], "color": "accent"},
        {"op": "logo", "ink": "ink", "at": ["pill_x + pill_w + 20", "h*0.8"], "scale": 0.2},
    ],
}


class FeedbackVarsTest(unittest.TestCase):
    """Specs chain layers off feedback vars (text_bottom, pill_x/pill_w). The editor's
    skip/only renders must measure skipped text/pill layers so those boxes stay exact."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-layout-fb-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(FEEDBACK_SPEC, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump(CAMPAIGN, f)
        camp = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(camp)
        state = campaign.run(camp, self.brand)
        self.pid = state["pieces"][0]["id"]

    def _el(self, payload, op):
        return next(e for e in payload["elements"] if e["op"] == op)

    def test_editor_opens_and_solo_boxes_match_full_render(self):
        ed = campaign.piece_editor(self.root, self.pid)
        lay = campaign.piece_layout(self.root, self.pid)
        for op in ("kicker", "logo"):
            self.assertEqual(tuple(self._el(ed, op)["box"]), tuple(self._el(lay, op)["box"]), op)

    def test_moving_text_drags_dependent_kicker(self):
        before = self._el(campaign.piece_layout(self.root, self.pid), "kicker")["box"]
        campaign.set_piece_move(self.root, self.pid, {1: [0, 40]})
        after = self._el(campaign.piece_layout(self.root, self.pid), "kicker")["box"]
        self.assertEqual(after[1], before[1] + 40)
        self.assertEqual(after[0], before[0])

    def test_moving_pill_drags_dependent_logo(self):
        before = self._el(campaign.piece_layout(self.root, self.pid), "logo")["box"]
        campaign.set_piece_move(self.root, self.pid, {3: [25, 0]})
        after = self._el(campaign.piece_layout(self.root, self.pid), "logo")["box"]
        self.assertEqual(after[0], before[0] + 25)
        self.assertEqual(after[1], before[1])


MULTIPHOTO_SPEC = {
    "id": "demo", "needs_photo": True,
    "layers": [
        {"op": "paper", "color": "paper"},
        {"op": "photo", "fit": "subject", "size": ["w", "h*0.5"]},
        {"op": "photo", "fit": "closeup", "size": ["w", "h*0.5"], "hide": "1"},
        {"op": "paste", "at": [0, 0]},
        {"op": "text", "ref": "copy.hook", "at": ["m", "h*0.8"], "width": "w-2*m",
         "max_h": "h*0.2", "size": "round(scale*0.06)", "color": "ink"},
    ],
}


class MultiPhotoChainTest(unittest.TestCase):
    """Two photo ops (one hidden per format) feeding a single paste are ONE movable unit:
    the cutout must carry whichever photo is active, not the hidden one."""

    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-layout-multi-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        Image.new("RGB", (64, 64), (200, 30, 30)).save(os.path.join(self.root, "assets", "a.png"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(MULTIPHOTO_SPEC, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump({**CAMPAIGN, "assets": {"default": "assets/a.png"}}, f)
        camp = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(camp)
        state = campaign.run(camp, self.brand)
        self.pid = state["pieces"][0]["id"]

    def test_cutout_carries_active_photo(self):
        from PIL import Image
        ed = campaign.piece_editor(self.root, self.pid)
        el = next(e for e in ed["elements"] if e["op"] == "photo")
        self.assertEqual(el["i"], 3)
        solo = Image.open(os.path.join(self.root, "review", "layout", self.pid, f"el-{el['i']}.png"))
        self.assertEqual(solo.getpixel((540, 200))[3], 255)
        base = Image.open(os.path.join(self.root, "review", "layout", self.pid, "base.png"))
        self.assertNotEqual(base.getpixel((540, 200))[:3], solo.getpixel((540, 200))[:3])


Z_SPEC = {
    "id": "demo", "needs_photo": False,
    "layers": [
        {"op": "paper", "color": "paper"},
        {"op": "badge", "text": " ", "at": ["m", "h*0.4"], "size": "round(scale*0.3)",
         "color": "accent", "text_color": "accent"},
        {"op": "text", "ref": "copy.hook", "at": ["m+20", "h*0.4+60"], "width": "w-2*m",
         "max_h": "h*0.2", "size": "round(scale*0.06)", "color": "ink"},
    ],
}
PAN_SPEC = {
    "id": "demo", "needs_photo": True,
    "layers": [
        {"op": "paper", "color": "paper"},
        {"op": "photo", "size": ["w", "h"]},
        {"op": "paste", "at": [0, 0]},
    ],
}


class ZOrderTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-layout-z-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(Z_SPEC, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump(CAMPAIGN, f)
        camp = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(camp)
        state = campaign.run(camp, self.brand)
        self.pid = state["pieces"][0]["id"]
        boxes = {e["i"]: e["box"] for e in campaign.piece_layout(self.root, self.pid)["elements"]}
        b, t = boxes[1], boxes[2]
        cx = round((b[0] + b[2]) / 2)
        y0 = round(max(b[1], t[1])) + 4
        y1 = round(min(b[3], t[3])) - 4
        self._slice = (slice(y0, y1), slice(cx - 50, cx + 50))

    def _region(self, img):
        import numpy as np
        return np.asarray(img.convert("RGB"))[self._slice].astype("float64")

    def test_z_swaps_stacking_and_persists(self):
        import numpy as np
        from PIL import Image
        camp = campaign.load_campaign(self.root)
        campaign.run(camp, self.brand, only_ids=[self.pid])
        before = self._region(Image.open(os.path.join(self.root, "out", "demo", self.pid + ".png")))
        self.assertGreater(float(before.std(axis=(0, 1)).max()), 1.0)  # text over badge
        campaign.set_piece_move(self.root, self.pid, {}, {}, {1: 5})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        after = self._region(Image.open(os.path.join(self.root, "out", "demo", self.pid + ".png")))
        self.assertLess(float(after.std(axis=(0, 1)).max()), 1.0)  # badge now covers the text
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["z"], {1: 5})
        ed = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(ed["z"], {1: 5})
        campaign.set_piece_move(self.root, self.pid, {}, {}, {})
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn(self.pid, style.get("pieces") or {})

    def test_unsaved_z_preview(self):
        import numpy as np
        from PIL import Image
        from urllib.parse import unquote
        ed = campaign.piece_editor(self.root, self.pid, parts="preview", z={1: 5})
        rel = unquote(ed["preview"].split("path=")[1].split("&")[0])
        img = Image.open(os.path.join(self.root, rel))
        self.assertLess(float(self._region(img).std(axis=(0, 1)).max()), 1.0)
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("z", (style.get("pieces") or {}).get(self.pid, {}))


class PanTest(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-layout-pan-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        im = Image.new("RGB", (512, 128), (200, 30, 30))
        for y in range(128):
            for x in range(256, 512):
                im.putpixel((x, y), (30, 30, 200))
        im.save(os.path.join(self.root, "assets", "a.png"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(PAN_SPEC, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump({**CAMPAIGN, "assets": {"default": "assets/a.png"}}, f)
        camp = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(camp)
        state = campaign.run(camp, self.brand)
        self.pid = state["pieces"][0]["id"]

    def test_pan_moves_image_inside_frame(self):
        from PIL import Image
        lay = campaign.piece_layout(self.root, self.pid)
        pt = (lay["w"] // 2, lay["h"] // 2)
        camp = campaign.load_campaign(self.root)
        campaign.set_piece_move(self.root, self.pid, {}, {1: [-1, 0]}, {})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        left = Image.open(os.path.join(self.root, "out", "demo", self.pid + ".png")).getpixel(pt)
        campaign.set_piece_move(self.root, self.pid, {}, {1: [1, 0]}, {})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        right = Image.open(os.path.join(self.root, "out", "demo", self.pid + ".png")).getpixel(pt)
        self.assertGreater(left[0], left[2])  # red half
        self.assertGreater(right[2], right[0])  # blue half
        ed = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(ed["pan"], {1: [1.0, 0.0]})
        el = next(e for e in ed["elements"] if e["op"] == "photo")
        self.assertGreater(el["slack"][0], 0)
        v = el["view"]
        self.assertEqual(v["full"], [lay["w"] + el["slack"][0], lay["h"] + el["slack"][1]])
        for a in (0, 1):
            self.assertTrue(0 <= v["org"][a] <= el["slack"][a])
        self.assertTrue(el["psrc"].startswith("/img?path="))
        campaign.set_piece_move(self.root, self.pid, {}, {1: [9, 0]}, {})
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["pan"], {1: [1.0, 0.0]})  # clamped


CLOSEUP_SPEC = {
    "id": "demo", "needs_photo": True,
    "layers": [
        {"op": "paper", "color": "paper"},
        {"op": "photo", "size": ["w", "h*0.6"], "at": [0, 0], "fit": "closeup"},
    ],
}


class CloseupViewTest(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-layout-closeup-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        im = Image.new("RGB", (128, 128), (200, 30, 30))
        for y in range(64, 128):
            for x in range(128):
                im.putpixel((x, y), (30, 30, 200))
        im.save(os.path.join(self.root, "assets", "a.png"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(CLOSEUP_SPEC, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump({**CAMPAIGN, "assets": {"default": "assets/a.png"}}, f)
        camp = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(camp)
        state = campaign.run(camp, self.brand)
        self.pid = state["pieces"][0]["id"]

    def test_closeup_view_geometry_and_pan(self):
        from PIL import Image
        lay = campaign.piece_layout(self.root, self.pid)
        ed = campaign.piece_editor(self.root, self.pid)
        el = next(e for e in ed["elements"] if e["op"] == "photo")
        v = el["view"]
        ph = round(lay["h"] * 0.6)
        self.assertEqual(v["full"][0], lay["w"])
        self.assertAlmostEqual(v["full"][1] - ph, el["slack"][1], delta=1)
        self.assertGreater(el["slack"][1], 0)
        for a in (0, 1):
            self.assertTrue(0 <= v["org"][a] <= el["slack"][a])
        pt = (lay["w"] // 2, ph // 2)
        camp = campaign.load_campaign(self.root)
        campaign.set_piece_move(self.root, self.pid, {}, {1: [0, -1]}, {})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        top = Image.open(os.path.join(self.root, "out", "demo", self.pid + ".png")).getpixel(pt)
        campaign.set_piece_move(self.root, self.pid, {}, {1: [0, 1]}, {})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        bottom = Image.open(os.path.join(self.root, "out", "demo", self.pid + ".png")).getpixel(pt)
        self.assertGreater(top[0], top[2])  # red half
        self.assertGreater(bottom[2], bottom[0])  # blue half

    def test_closeup_zoom_tightens_window(self):
        from PIL import Image
        lay = campaign.piece_layout(self.root, self.pid)
        ph = round(lay["h"] * 0.6)
        pt = (lay["w"] // 2, ph - 3)
        png = os.path.join(self.root, "out", "demo", self.pid + ".png")
        camp = campaign.load_campaign(self.root)
        base = Image.open(png).getpixel(pt)
        self.assertGreater(base[2], base[0])  # blue bottom at zoom 1
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {1: 2.0})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        tight = Image.open(png).getpixel(pt)
        self.assertGreater(tight[0], tight[2])  # zoomed window stays in the red half


class SaveRenderSplitTest(unittest.TestCase):
    """Save persists adjustments without touching the piece PNG; Render (piece_layout
    with touch=True) re-renders in place, keeps the approval and stamps a fresh
    updated_at so the review grid's cache-busted URL loads the new image."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-save-render-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(SPEC, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump(CAMPAIGN, f)
        camp = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(camp)
        state = campaign.run(camp, self.brand)
        self.pid = state["pieces"][0]["id"]
        self.png = os.path.join(self.root, "out", "demo", self.pid + ".png")

    def _piece(self):
        return next(p for p in campaign._read_state(self.root)["pieces"] if p["id"] == self.pid)

    def _approve(self):
        state = campaign._read_state(self.root)
        for p in state["pieces"]:
            if p["id"] == self.pid:
                p.update(status="approved", delivered=True, delivery_path="x",
                         updated_at="2026-01-01T00:00:00Z")
        with open(os.path.join(self.root, "state.json"), "w", encoding="utf-8") as f:
            json.dump(state, f)

    def _text_index(self):
        lay = campaign.piece_layout(self.root, self.pid)
        return next(e for e in lay["elements"] if e["op"] == "text")["i"]

    def test_save_only_keeps_png(self):
        ti = self._text_index()
        with open(self.png, "rb") as f:
            before = f.read()
        campaign.set_piece_move(self.root, self.pid, {ti: [60, 40]})
        with open(self.png, "rb") as f:
            self.assertEqual(f.read(), before)
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["move"], {ti: [60, 40]})

    def test_render_updates_png_keeps_approval_and_touches(self):
        self._approve()
        ti = self._text_index()
        with open(self.png, "rb") as f:
            before = f.read()
        campaign.set_piece_move(self.root, self.pid, {ti: [60, 40]})
        campaign.piece_layout(self.root, self.pid, touch=True)
        with open(self.png, "rb") as f:
            self.assertNotEqual(f.read(), before)
        p = self._piece()
        self.assertEqual(p["status"], "approved")
        self.assertTrue(p["delivered"])
        self.assertEqual(p["delivery_path"], "x")
        self.assertNotEqual(p["updated_at"], "2026-01-01T00:00:00Z")

    def test_layout_without_touch_keeps_updated_at(self):
        self._approve()
        campaign.piece_layout(self.root, self.pid)
        self.assertEqual(self._piece()["updated_at"], "2026-01-01T00:00:00Z")


class PanUnitKeyTest(unittest.TestCase):
    """With photo+grade+paste the editor exposes the unit by its paste layer index;
    pan saved under that key must still reach the photo crop in the final render."""

    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-pan-unit-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        img = Image.new("RGB", (64, 64))
        for y in range(64):
            for x in range(64):
                img.putpixel((x, y), (200, 30, 30) if y < 32 else (30, 30, 200))
        img.save(os.path.join(self.root, "assets", "a.png"))
        spec = {"id": "demo", "needs_photo": True, "layers": [
            {"op": "paper", "color": "paper"},
            {"op": "photo", "size": ["w", "h*0.6"]},
            {"op": "grade", "target": "photo", "vignette": 0, "grain": 0},
            {"op": "paste", "at": [0, 0]},
        ]}
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(spec, f)
        camp = {**CAMPAIGN, "assets": {"default": "assets/a.png"}}
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump(camp, f)
        c = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(c)
        state = campaign.run(c, self.brand)
        self.pid = state["pieces"][0]["id"]

    def test_pan_by_exposed_unit_key_changes_render(self):
        from PIL import Image
        lay = campaign.piece_layout(self.root, self.pid)
        ed = campaign.piece_editor(self.root, self.pid)
        el = next(e for e in ed["elements"] if e["op"] == "photo")
        self.assertEqual(el["i"], 3)  # paste layer, not the photo layer (1)
        self.assertGreater(el["slack"][1], 0)
        pt = (lay["w"] // 2, round(lay["h"] * 0.6) // 2)
        png = os.path.join(self.root, "out", "demo", self.pid + ".png")
        camp = campaign.load_campaign(self.root)
        campaign.set_piece_move(self.root, self.pid, {}, {el["i"]: [0, -1]}, {})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        top = Image.open(png).getpixel(pt)
        campaign.set_piece_move(self.root, self.pid, {}, {el["i"]: [0, 1]}, {})
        campaign.run(camp, self.brand, only_ids=[self.pid])
        bottom = Image.open(png).getpixel(pt)
        self.assertGreater(top[0], top[2])  # red half
        self.assertGreater(bottom[2], bottom[0])  # blue half


class ZoomTest(unittest.TestCase):
    """Photo zoom shrinks the crop window around its center, persists clamped to
    1..4 under the exposed unit key, and combines with pan in the final render."""

    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-zoom-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        img = Image.new("RGB", (64, 64), (30, 30, 200))
        for y in range(12, 52):
            for x in range(12, 52):
                img.putpixel((x, y), (200, 30, 30))
        img.save(os.path.join(self.root, "assets", "a.png"))
        spec = {"id": "demo", "needs_photo": True, "layers": [
            {"op": "paper", "color": "paper"},
            {"op": "photo", "size": ["w", "h*0.6"]},
            {"op": "grade", "target": "photo", "vignette": 0, "grain": 0},
            {"op": "paste", "at": [0, 0]},
        ]}
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(spec, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump({**CAMPAIGN, "assets": {"default": "assets/a.png"}}, f)
        c = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(c)
        state = campaign.run(c, self.brand)
        self.pid = state["pieces"][0]["id"]
        self.png = os.path.join(self.root, "out", "demo", self.pid + ".png")

    def _render(self, pan=None, zoom=None):
        from PIL import Image
        campaign.set_piece_move(self.root, self.pid, {}, pan or {}, {}, zoom or {})
        camp = campaign.load_campaign(self.root)
        campaign.run(camp, self.brand, only_ids=[self.pid])
        return Image.open(self.png)

    def test_zoom_persists_clamped_and_drops_unity(self):
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {3: 2.5})
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["zoom"], {3: 2.5})
        ed = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(ed["zoom"], {3: 2.5})
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {3: 9})
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["zoom"], {3: 4.0})
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {3: 1.0})
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("zoom", style.get("pieces", {}).get(self.pid, {}))
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {3: 0.4})
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("zoom", style.get("pieces", {}).get(self.pid, {}))

    def test_zoom_tightens_render_and_pan_still_works(self):
        corner, center = (4, 4), None
        lay = campaign.piece_layout(self.root, self.pid)
        center = (lay["w"] // 2, round(lay["h"] * 0.6) // 2)
        base = self._render()
        self.assertGreater(base.getpixel(corner)[2], base.getpixel(corner)[0])  # blue edge
        self.assertGreater(base.getpixel(center)[0], base.getpixel(center)[2])
        zoomed = self._render(zoom={3: 2.0})
        self.assertGreater(zoomed.getpixel(corner)[0], zoomed.getpixel(corner)[2])  # red now
        self.assertGreater(zoomed.getpixel(center)[0], zoomed.getpixel(center)[2])
        panned = self._render(pan={3: [0, -1]}, zoom={3: 2.0})
        self.assertGreater(panned.getpixel(corner)[2], panned.getpixel(corner)[0])  # blue again
        self.assertGreater(panned.getpixel(center)[2], panned.getpixel(center)[0])  # window slid up

    def test_preview_key_changes_with_zoom(self):
        a = campaign.piece_editor(self.root, self.pid, parts="preview")
        b = campaign.piece_editor(self.root, self.pid, parts="preview", zoom={3: 2.0})
        self.assertNotEqual(a["preview"], b["preview"])
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("zoom", style.get("pieces", {}).get(self.pid, {}))  # preview never persists

    def test_resize_and_crop_zoom_primitive(self):
        from PIL import Image
        from kit import primitives
        img = Image.open(os.path.join(self.root, "assets", "a.png"))
        wide = primitives.resize_and_crop(img, (64, 32))
        tight = primitives.resize_and_crop(img, (64, 32), zoom=2.0)
        self.assertGreater(wide.getpixel((2, 2))[2], wide.getpixel((2, 2))[0])
        self.assertGreater(tight.getpixel((2, 2))[0], tight.getpixel((2, 2))[2])


class SizeTest(unittest.TestCase):
    """Per-unit resize scales the element around its own center, persists clamped to
    0.25..3 under the exposed unit key, and reaches the final render and crop view."""

    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-size-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        img = Image.new("RGB", (64, 64), (30, 30, 200))
        for y in range(12, 52):
            for x in range(12, 52):
                img.putpixel((x, y), (200, 30, 30))
        img.save(os.path.join(self.root, "assets", "a.png"))
        spec = {"id": "demo", "needs_photo": True, "layers": [
            {"op": "paper", "color": "paper"},
            {"op": "photo", "size": ["w", "h*0.6"]},
            {"op": "grade", "target": "photo", "vignette": 0, "grain": 0},
            {"op": "paste", "at": [0, 0]},
        ]}
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(spec, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump({**CAMPAIGN, "assets": {"default": "assets/a.png"}}, f)
        c = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(c)
        state = campaign.run(c, self.brand)
        self.pid = state["pieces"][0]["id"]
        self.png = os.path.join(self.root, "out", "demo", self.pid + ".png")

    def _render(self, size=None, move=None):
        from PIL import Image
        campaign.set_piece_move(self.root, self.pid, move or {}, {}, {}, {}, size or {})
        camp = campaign.load_campaign(self.root)
        campaign.run(camp, self.brand, only_ids=[self.pid])
        return Image.open(self.png)

    def _photo_el(self, ed):
        return next(e for e in ed["elements"] if e["op"] == "photo")

    def test_size_persists_clamped_and_drops_unity(self):
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {}, {3: 2.5})
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["size"], {3: 2.5})
        ed = campaign.piece_editor(self.root, self.pid)
        self.assertEqual(ed["size"], {3: 2.5})
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {}, {3: 9})
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["size"], {3: 3.0})
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {}, {3: 0.01})
        style = campaign.load_style(self.root, "demo")
        self.assertEqual(style["pieces"][self.pid]["size"], {3: 0.25})
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {}, {3: 1.0})
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("size", style.get("pieces", {}).get(self.pid, {}))

    def test_size_scales_box_around_center(self):
        plain = self._photo_el(campaign.piece_editor(self.root, self.pid))
        campaign.set_piece_move(self.root, self.pid, {}, {}, {}, {}, {3: 2.0})
        big = self._photo_el(campaign.piece_editor(self.root, self.pid))
        pb, bb = plain["box"], big["box"]
        self.assertAlmostEqual(bb[2] - bb[0], (pb[2] - pb[0]) * 2, delta=2)
        self.assertAlmostEqual(bb[3] - bb[1], (pb[3] - pb[1]) * 2, delta=2)
        self.assertAlmostEqual((bb[0] + bb[2]) / 2, (pb[0] + pb[2]) / 2, delta=1)
        self.assertAlmostEqual((bb[1] + bb[3]) / 2, (pb[1] + pb[3]) / 2, delta=1)
        pv, bv = plain["view"], big["view"]
        self.assertAlmostEqual(bv["full"][0], pv["full"][0] * 2, delta=2)
        self.assertAlmostEqual(bv["full"][1], pv["full"][1] * 2, delta=2)

    def test_size_reaches_final_render(self):
        lay = campaign.piece_layout(self.root, self.pid)
        corner, paper_at = (4, 4), (4, lay["h"] - 4)
        base = self._render()
        self.assertGreater(base.getpixel(corner)[2], base.getpixel(corner)[0])  # blue edge
        small = self._render(size={3: 0.5})
        self.assertLess(max(abs(a - b) for a, b in
                            zip(small.getpixel(corner), base.getpixel(paper_at))), 8)
        cx, cy = lay["w"] // 2, round(lay["h"] * 0.6) // 2
        self.assertGreater(small.getpixel((cx, cy))[0], small.getpixel((cx, cy))[2])
        shifted = self._render(size={3: 0.5}, move={3: [40, 0]})
        self.assertGreater(shifted.getpixel((cx + 40, cy))[0], shifted.getpixel((cx + 40, cy))[2])
        outside = cx + 40 - lay["w"] // 4 - 10
        self.assertLess(max(abs(a - b) for a, b in
                            zip(shifted.getpixel((outside, cy)), base.getpixel(paper_at))), 8)

    def test_preview_key_changes_with_size(self):
        a = campaign.piece_editor(self.root, self.pid, parts="preview")
        b = campaign.piece_editor(self.root, self.pid, parts="preview", size={3: 2.0})
        self.assertNotEqual(a["preview"], b["preview"])
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("size", style.get("pieces", {}).get(self.pid, {}))


class VectorTest(unittest.TestCase):
    """SVG export keeps text/shapes as vector with embedded fonts, embeds the photo and
    base plate as rasters, and honours the editor overrides as group transforms."""

    def setUp(self):
        from PIL import Image
        self.root = tempfile.mkdtemp(prefix="ck-svg-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        os.makedirs(os.path.join(self.root, "templates"))
        os.makedirs(os.path.join(self.root, "assets"))
        img = Image.new("RGB", (64, 64), (30, 30, 200))
        for y in range(12, 52):
            for x in range(12, 52):
                img.putpixel((x, y), (200, 30, 30))
        img.save(os.path.join(self.root, "assets", "a.png"))
        spec = {"id": "demo", "needs_photo": True, "layers": [
            {"op": "paper", "color": "paper"},
            {"op": "photo", "size": ["w", "h*0.6"]},
            {"op": "grade", "target": "photo", "vignette": 0, "grain": 0},
            {"op": "paste", "at": [0, 0]},
            {"op": "text", "ref": "copy.hook", "at": ["w*0.5", "h*0.8"],
             "size": "scale*0.06", "color": "white", "align": "center"},
        ]}
        with open(os.path.join(self.root, "templates", "demo.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(spec, f)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump({**CAMPAIGN, "assets": {"default": "assets/a.png"},
                       "copy": {"default": {"hook": "Vector words", "program": "Demo"}}}, f)
        c = campaign.load_campaign(self.root)
        self.brand = campaign.brand_for(c)
        state = campaign.run(c, self.brand)
        self.pid = state["pieces"][0]["id"]

    def test_svg_structure_and_vector_text(self):
        import xml.etree.ElementTree as ET
        out = campaign.piece_svg(self.root, self.pid)
        root = ET.fromstring(out["svg"])
        ns = "{http://www.w3.org/2000/svg}"
        texts = [t.text for t in root.iter(ns + "text")]
        self.assertIn("Vector", texts)
        self.assertIn("words", texts)
        self.assertIn("@font-face", out["svg"])
        self.assertEqual(len(list(root.iter(ns + "image"))), 2)  # base plate + photo cutout
        self.assertEqual(root.get("width"), str(out["w"]))

    def test_svg_overrides_apply_without_persisting(self):
        out = campaign.piece_svg(self.root, self.pid, move={4: [30, 20]}, size={4: 2.0},
                                 z={3: 9})
        self.assertIn("translate(30.00,20.00)", out["svg"])
        self.assertIn("scale(2.0000)", out["svg"])
        groups = out["svg"].split("<g ")[1:]
        self.assertIn("data:image/png", groups[-1])  # photo ranked last by z
        style = campaign.load_style(self.root, "demo")
        self.assertNotIn("size", style.get("pieces", {}).get(self.pid, {}))
        self.assertNotIn("move", style.get("pieces", {}).get(self.pid, {}))

    def test_svg_photo_pan_zoom_reaches_embedded_cutout(self):
        import hashlib
        a = campaign.piece_svg(self.root, self.pid)
        b = campaign.piece_svg(self.root, self.pid, zoom={3: 2.0}, pan={3: [0, -1]})
        self.assertNotEqual(hashlib.sha1(a["svg"].encode()).hexdigest(),
                            hashlib.sha1(b["svg"].encode()).hexdigest())


if __name__ == "__main__":
    unittest.main()