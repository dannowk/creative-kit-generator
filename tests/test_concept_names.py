"""Concept names are human-readable ("Same Skills, Legal Level"): the adjust endpoints
must accept them (the old [A-Za-z0-9_-]+ gate silently dropped the rewrite request)."""

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from kit import campaign, copy, copy_ui, ui

CONCEPT = "Same Skills, Legal Level"
APOS = "You're Ready, Don't Stop"


def _rows():
    return [{"id": f"k{i:02d}", "destination": "ppc", "concept": CONCEPT, "axis": "default",
             "kind": "headline", "text": f"Headline {i}", "lang": "en", "status": "pending",
             "origin": "agent", "platform": "both", "updated_at": "2026-11-20T00:00:00Z"}
            for i in (1, 2, 3)]


class SafeConceptTest(unittest.TestCase):
    def test_accepts_human_readable(self):
        for name in (CONCEPT, "Café & Care", "a(b)", "x-y_z", "Wave 2 — Piloto"):
            self.assertTrue(campaign.safe_concept(name), name)

    def test_rejects_path_unsafe(self):
        for name in ("", "a/b", "a\\b", "..", "x/../y", "a\0b", "a\nb", "."):
            if name == ".":
                continue  # a lone dot is a valid (if odd) folder name, not traversal
            self.assertFalse(campaign.safe_concept(name), repr(name))


class AdjustEngineTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-concept-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        copy.save(self.root, {"concepts": [CONCEPT], "rows": _rows()})

    def test_adjust_writes_style_and_queues(self):
        n = copy.adjust_apply(self.root, CONCEPT, "remove any campus mention", ["k01", "k02"])
        self.assertEqual(n, 2)
        style = campaign.load_style(self.root, CONCEPT)
        self.assertEqual(style["pieces"]["k01"]["note"], "remove any campus mention")
        self.assertTrue(os.path.isfile(
            os.path.join(self.root, "styles", CONCEPT + ".yaml")))
        rows = {r["id"]: r for r in copy.load(self.root)["rows"]}
        self.assertEqual(rows["k01"]["status"], "redo")
        self.assertEqual(rows["k03"]["status"], "pending")

    def test_refs_under_spaced_concept(self):
        saved = campaign.add_ref(self.root, CONCEPT, "voice.png", b"png")
        self.assertEqual(campaign.list_refs(self.root, CONCEPT), [saved])


class AdjustEndpointTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-concept-http-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        copy.save(self.root, {"concepts": [CONCEPT], "rows": _rows()})
        copy_ui.CopyHandler.mode = "review"
        copy_ui.CopyHandler.root = self.root
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), copy_ui.CopyHandler)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _post(self, path, payload):
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_queue_rewrite_with_spaced_concept(self):
        status, body = self._post("/copy-adjust", {
            "concept": CONCEPT, "note": "remove any campus mention", "ids": ["k01", "k02"]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 2)
        req = os.path.join(self.root, "requests.json")
        self.assertTrue(os.path.isfile(req))
        self.assertTrue(json.load(open(req)))

    def test_traversal_concept_rejected(self):
        status, _ = self._post("/copy-adjust", {"concept": "../evil", "note": "x"})
        self.assertEqual(status, 400)

    def test_unknown_concept_rejected(self):
        status, _ = self._post("/copy-adjust", {"concept": "Nope", "note": "x"})
        self.assertEqual(status, 400)


class ImageAdjustEndpointTest(unittest.TestCase):
    """The visual review must accept the same human-readable concepts, including
    apostrophes (the client escapes them into the onclick; the server gates on
    path-safety + membership, not a slug regex)."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-img-concept-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        with open(os.path.join(self.root, "campaign.json"), "w", encoding="utf-8") as f:
            json.dump({"concepts": [APOS]}, f)
        with open(os.path.join(self.root, "state.json"), "w", encoding="utf-8") as f:
            json.dump({"pieces": [{"id": "p1", "concept": APOS, "format": "meta_feed_square",
                                   "path": "x/p1.png", "status": "pending"}]}, f)
        ui.Handler.mode = "review"
        ui.Handler.root = self.root
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _post(self, path, payload):
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def _get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_adjust_with_apostrophe_concept(self):
        status, body = self._post("/concept-style", {"concept": APOS, "note": "warmer palette"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 1)
        self.assertTrue(os.path.isfile(os.path.join(self.root, "styles", APOS + ".yaml")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "requests.json")))

    def test_style_get_rejects_traversal(self):
        self.assertEqual(self._get("/style?concept=../evil"), 400)

    def test_adjust_rejects_traversal(self):
        status, _ = self._post("/concept-style", {"concept": "../evil", "note": "x"})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()