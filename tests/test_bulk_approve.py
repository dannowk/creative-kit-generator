"""Bulk approval: "approve all / approve selected" in both reviews.

Copy rows go through copy.decide_many + POST /decide-many; visual pieces go through
POST /decision-many. Both apply every matching id in one locked write, clear the note,
stamp the decision and re-derive the work queue. Bulk redo is refused (each rewrite
needs its own note); unknown ids are ignored, not fatal.
"""

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from kit import copy, copy_ui, ui


def _row(**kw):
    r = {"id": "k01", "destination": "overlay", "concept": "clean", "axis": "default",
         "kind": "hook", "text": "Your week, planned in minutes.", "lang": "en",
         "status": "pending", "note": "", "origin": "agent",
         "updated_at": "2026-11-15T00:00:00Z", "updated_by": "agent"}
    r.update(kw)
    return r


def _rows():
    return [_row(id="k01"),
            _row(id="k02", kind="cta", text="Learn more"),
            _row(id="k03", kind="kicker", text="NEW")]


def _piece(pid, status="pending", **kw):
    p = {"id": pid, "concept": "clean", "format": "meta_feed_square",
         "path": f"clean/{pid}.png", "status": status, "asset": "job-01.png"}
    p.update(kw)
    return p


class CopyDecideManyTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-bulk-copy-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        copy.save(self.root, {"concepts": ["clean"], "rows": _rows()})

    def _by_id(self):
        return {r["id"]: r for r in copy.load(self.root)["rows"]}

    def test_approves_many_and_stamps(self):
        n = copy.decide_many(self.root, ["k01", "k02"], "approved", who="Dann")
        self.assertEqual(n, 2)
        rows = self._by_id()
        for rid in ("k01", "k02"):
            self.assertEqual(rows[rid]["status"], "approved")
            self.assertEqual(rows[rid]["updated_by"], "Dann")
            self.assertNotEqual(rows[rid]["updated_at"], "2026-11-15T00:00:00Z")
        self.assertEqual(rows["k03"]["status"], "pending")

    def test_clears_note_on_approve(self):
        copy.decide(self.root, "k01", "redo", note="shorter")
        copy.decide_many(self.root, ["k01"], "approved")
        self.assertEqual(self._by_id()["k01"].get("note", ""), "")

    def test_reject_clears_note_too(self):
        copy.decide(self.root, "k01", "redo", note="shorter")
        n = copy.decide_many(self.root, ["k01"], "rejected")
        self.assertEqual(n, 1)
        r = self._by_id()["k01"]
        self.assertEqual(r["status"], "rejected")
        self.assertEqual(r.get("note", ""), "")

    def test_unknown_ids_ignored(self):
        self.assertEqual(copy.decide_many(self.root, ["k01", "k99"], "approved"), 1)
        self.assertEqual(self._by_id()["k01"]["status"], "approved")

    def test_empty_ids_noop(self):
        self.assertEqual(copy.decide_many(self.root, [], "approved"), 0)
        self.assertTrue(all(r["status"] == "pending" for r in self._by_id().values()))

    def test_bulk_redo_raises(self):
        with self.assertRaises(ValueError):
            copy.decide_many(self.root, ["k01"], "redo")

    def test_invalid_status_raises(self):
        with self.assertRaises(ValueError):
            copy.decide_many(self.root, ["k01"], "bogus")

    def test_approve_empties_the_work_queue(self):
        copy.decide(self.root, "k01", "redo", note="shorter")
        self.assertTrue(copy.sync_requests(self.root, copy.load(self.root)))
        copy.decide_many(self.root, ["k01"], "approved")
        self.assertEqual(copy.sync_requests(self.root, copy.load(self.root)), [])

    def test_concurrent_bulk_calls_do_not_clobber(self):
        ts = [threading.Thread(target=copy.decide_many, args=(self.root, ids, "approved"))
              for ids in (["k01"], ["k02", "k03"])]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertTrue(all(r["status"] == "approved" for r in self._by_id().values()))


class CopyBulkEndpointTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-bulk-copy-http-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        copy.save(self.root, {"concepts": ["clean"], "rows": _rows()})
        copy_ui.CopyHandler.mode = "review"
        copy_ui.CopyHandler.root = self.root
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), copy_ui.CopyHandler)
        self.addCleanup(self.server.server_close)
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

    def _status(self):
        return {r["id"]: r["status"] for r in copy.load(self.root)["rows"]}

    def test_approve_selected(self):
        status, body = self._post("/decide-many", {"ids": ["k01", "k02"], "status": "approved"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 2)
        self.assertEqual(self._status(), {"k01": "approved", "k02": "approved", "k03": "pending"})

    def test_approve_all(self):
        status, body = self._post("/decide-many",
                                  {"ids": ["k01", "k02", "k03"], "status": "approved"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 3)
        self.assertTrue(all(s == "approved" for s in self._status().values()))

    def test_reject_selected(self):
        status, body = self._post("/decide-many", {"ids": ["k01"], "status": "rejected"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self._status()["k01"], "rejected")

    def test_unknown_ids_count_zero(self):
        status, body = self._post("/decide-many", {"ids": ["k99"], "status": "approved"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 0)

    def test_ids_must_be_list(self):
        self.assertEqual(self._post("/decide-many", {"ids": "k01"})[0], 400)

    def test_ids_must_be_strings(self):
        self.assertEqual(self._post("/decide-many", {"ids": [1, 2]})[0], 400)

    def test_bulk_redo_rejected(self):
        self.assertEqual(self._post("/decide-many", {"ids": ["k01"], "status": "redo"})[0], 400)

    def test_invalid_status_rejected(self):
        self.assertEqual(self._post("/decide-many", {"ids": ["k01"], "status": "bogus"})[0], 400)


class VisualBulkEndpointTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ck-bulk-img-http-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        with open(os.path.join(self.root, "state.json"), "w", encoding="utf-8") as f:
            json.dump({"pieces": [
                _piece("p1", "redo", note="bigger logo", decided_at="2026-11-15T00:00:00Z",
                       queued=True, delivered=True, delivery_path="old/p1.png"),
                _piece("p2"), _piece("p3")]}, f)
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
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def _pieces(self):
        with open(os.path.join(self.root, "state.json"), encoding="utf-8") as f:
            return {p["id"]: p for p in json.load(f)["pieces"]}

    def test_approve_selected_clears_note_and_queue(self):
        status, body = self._post("/decision-many", {"ids": ["p1", "p2"], "status": "approved"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 2)
        ps = self._pieces()
        for pid in ("p1", "p2"):
            self.assertEqual(ps[pid]["status"], "approved")
            self.assertNotIn("note", ps[pid])
            self.assertNotIn("decided_at", ps[pid])
            self.assertNotIn("queued", ps[pid])
        self.assertEqual(ps["p3"]["status"], "pending")

    def test_approve_keeps_delivered(self):
        self._post("/decision-many", {"ids": ["p1"], "status": "approved"})
        p1 = self._pieces()["p1"]
        self.assertTrue(p1.get("delivered"))
        self.assertEqual(p1.get("delivery_path"), "old/p1.png")

    def test_approve_all_empties_requests(self):
        status, body = self._post("/decision-many",
                                  {"ids": ["p1", "p2", "p3"], "status": "approved"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 3)
        with open(os.path.join(self.root, "requests.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), [])

    def test_reject_queues_and_drops_delivery(self):
        status, body = self._post("/decision-many", {"ids": ["p1"], "status": "rejected"})
        self.assertEqual(status, 200, body)
        p1 = self._pieces()["p1"]
        self.assertEqual(p1["status"], "rejected")
        self.assertTrue(p1["queued"])
        self.assertTrue(p1["decided_at"])
        self.assertNotIn("delivered", p1)
        self.assertNotIn("delivery_path", p1)
        with open(os.path.join(self.root, "requests.json"), encoding="utf-8") as f:
            self.assertEqual([b["id"] for b in json.load(f)], ["p1"])

    def test_unknown_ids_count_zero(self):
        status, body = self._post("/decision-many", {"ids": ["p99"], "status": "approved"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["count"], 0)

    def test_ids_must_be_list(self):
        self.assertEqual(self._post("/decision-many", {"ids": "p1"})[0], 400)

    def test_ids_must_be_strings(self):
        self.assertEqual(self._post("/decision-many", {"ids": [1]})[0], 400)

    def test_bulk_redo_rejected(self):
        self.assertEqual(self._post("/decision-many", {"ids": ["p1"], "status": "redo"})[0], 400)

    def test_invalid_status_rejected(self):
        self.assertEqual(self._post("/decision-many", {"ids": ["p1"], "status": "bogus"})[0], 400)


if __name__ == "__main__":
    unittest.main()