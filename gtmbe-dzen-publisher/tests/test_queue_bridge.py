import json
from pathlib import Path
import tempfile
import unittest
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from queue_bridge import load_inbox, queue_plan, receipt_list


class QueueBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.data = {"content_id":"id1","origin":"owner","title":"Title","body_html":"<p>Body.</p>"}
        (self.folder/"a.json").write_text(json.dumps(self.data))
        self.records = load_inbox(self.folder)
        self.digest = self.records["id1"][1]["sha256"]

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self,status=None,approved=False,changed=False):
        if approved:
            self.records["id1"][1].update(approval_state="approved",approved_sha256=self.digest)
        entries = {} if status is None else {"id1":{"status":status,"sha256":"different" if changed else self.digest}}
        return queue_plan(self.records,{"entries":entries})[0]["action"]

    def test_draft_then_wait_for_approval(self):
        self.assertEqual(self.plan(),"DRAFT_REQUIRED")
        self.assertEqual(self.plan("DRAFT_VERIFIED"),"AWAITING_APPROVAL")
        self.assertEqual(self.plan("DRAFT_VERIFIED",approved=True),"PUBLISH_READY")

    def test_unknown_attempt_not_repeated(self):
        for status in ("DRAFT_ATTEMPT_STARTED","PUBLISH_ATTEMPT_STARTED"):
            self.assertEqual(self.plan(status,approved=True),"MANUAL_RECONCILIATION_REQUIRED")

    def test_moderation_only_verify(self):
        self.assertEqual(self.plan("PUBLISH_SUBMITTED_UNVERIFIED",approved=True),"VERIFY_REQUIRED")
        self.assertEqual(self.plan("PUBLISHED_VERIFIED",approved=True),"DONE")

    def test_changed_content_blocked(self):
        self.assertEqual(self.plan("DRAFT_VERIFIED",approved=True,changed=True),"CONTENT_CHANGED_RECONCILE")

    def test_duplicate_content_ids_rejected(self):
        (self.folder/"b.json").write_text(json.dumps(self.data))
        with self.assertRaises(ValueError):
            load_inbox(self.folder)

    def test_receipts_distinguish_candidate_from_public(self):
        receipts=receipt_list({"entries":{
            "a":{"status":"PUBLISH_SUBMITTED_UNVERIFIED","candidate_url":"https://dzen.ru/a/abc"},
            "b":{"status":"PUBLISHED_VERIFIED","live_url":"https://dzen.ru/a/xyz","updated_at":"2026-12-25T00:00:00Z"}
        }})
        self.assertNotIn("live_url",receipts[0])
        self.assertEqual(receipts[0]["candidate_url"],"https://dzen.ru/a/abc")
        self.assertEqual(receipts[1]["live_url"],"https://dzen.ru/a/xyz")
        self.assertEqual(receipts[1]["provider_post_id"],"xyz")
        self.assertNotIn("published_at",receipts[1])
