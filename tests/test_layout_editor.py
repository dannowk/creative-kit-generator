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


if __name__ == "__main__":
    unittest.main()