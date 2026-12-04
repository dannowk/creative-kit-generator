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
        for name in ("base.png", "preview.png", f"el-{el['i']}.png"):
            self.assertTrue(os.path.isfile(os.path.join(d, name)), name)
        from PIL import Image
        base = Image.open(os.path.join(d, "base.png"))
        prev = Image.open(os.path.join(d, "preview.png"))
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


if __name__ == "__main__":
    unittest.main()