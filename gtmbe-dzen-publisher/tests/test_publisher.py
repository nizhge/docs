import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from publisher import (ArticleHTML, approved_for_publish, checked_dzen_url,
                       ledger_lock, load_article, mark, record_for, run_article)


class FakeStudio:
    def __init__(self):
        self.drafts = 0
        self.publishes = 0

    def verify_channel(self):
        pass

    def create_draft(self, article):
        self.drafts += 1
        return "https://dzen.ru/studio/editor/test"

    def submit_draft(self, article, draft_url, before_final):
        before_final()
        self.publishes += 1
        return "https://dzen.ru/a/test"

    def verify_public(self, article, url):
        if getattr(self, "pending", False):
            raise ValueError("Waiting for public availability")


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_path = self.root / "ledger.json"
        self.article_path = self.root / "article.json"
        self.data = {"content_id": "test", "origin": "owner", "title": "Title",
                     "body_html": '<p>Hello <strong>world</strong>.</p><h2>Next</h2>',
                     "approval_state": "not_requested"}
        self.article_path.write_text(json.dumps(self.data))
        self.a = load_article(self.article_path)
        self.cfg = {"expected_channel": "GTMBE"}
        self.studio = FakeStudio()

    def tearDown(self):
        self.tmp.cleanup()

    def test_article_text(self):
        self.assertEqual(self.a["body_text"], "Hello world. Next")

    def test_reject_script_and_remote_image(self):
        for html in ("<script>bad</script>", '<img src="https://example.com/a.png">', '<a href="javascript:bad">bad</a>'):
            with self.subTest(html=html), self.assertRaises(ValueError):
                parser = ArticleHTML()
                parser.feed(html)
    
    def test_reject_lookalike_and_noncanonical(self):
        for url in ("https://dzen.ru.evil/a/x", "https://dzen.ru/studio", "http://dzen.ru/a/x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                checked_dzen_url(url, article=True)

    def test_draft_is_idempotent(self):
        for _ in range(2):
            result = run_article(self.studio, self.a, self.cfg, self.state_path, "draft")
            self.assertEqual(result["status"], "DRAFT_VERIFIED")
        self.assertEqual(self.studio.drafts, 1)
        self.assertEqual(self.studio.publishes, 0)

    def test_changed_content_not_reused(self):
        run_article(self.studio, self.a, self.cfg, self.state_path, "draft")
        with self.assertRaises(ValueError):
            run_article(self.studio, {**self.a, "sha256": "different"}, self.cfg, self.state_path, "draft")

    def test_live_requires_approval_and_opt_in(self):
        run_article(self.studio, self.a, self.cfg, self.state_path, "draft")
        with patch.dict(os.environ, {"GTMBE_DZEN_AUTOPUBLISH": "true"}):
            with self.assertRaises(ValueError):
                run_article(self.studio, self.a, self.cfg, self.state_path, "publish")
        self.assertEqual(self.studio.publishes, 0)

    def test_verified_publication_receipt(self):
        run_article(self.studio, self.a, self.cfg, self.state_path, "draft")
        approved = {**self.a, "approval_state": "approved", "approved_sha256": self.a["sha256"]}
        with patch.dict(os.environ, {"GTMBE_DZEN_AUTOPUBLISH": "true"}):
            result = run_article(self.studio, approved, self.cfg, self.state_path, "publish")
            self.assertEqual(result["status"], "PUBLISHED_VERIFIED")
            self.assertEqual(result["live_url"], "https://dzen.ru/a/test")
            with self.assertRaises(ValueError):
                run_article(self.studio, approved, self.cfg, self.state_path, "publish")

    def test_unknown_publish_attempt_blocks_retry(self):
        run_article(self.studio, self.a, self.cfg, self.state_path, "draft")
        with ledger_lock(self.state_path) as ledger:
            mark(self.state_path, ledger, self.a, "PUBLISH_ATTEMPT_STARTED")
        approved = {**self.a, "approval_state": "approved", "approved_sha256": self.a["sha256"]}
        with patch.dict(os.environ, {"GTMBE_DZEN_AUTOPUBLISH": "true"}):
            with self.assertRaises(ValueError):
                run_article(self.studio, approved, self.cfg, self.state_path, "publish")
        self.assertEqual(self.studio.publishes, 0)

    def test_pending_publication_can_be_verified_without_resubmitting(self):
        run_article(self.studio, self.a, self.cfg, self.state_path, "draft")
        approved = {**self.a, "approval_state": "approved", "approved_sha256": self.a["sha256"]}
        self.studio.pending = True
        with patch.dict(os.environ, {"GTMBE_DZEN_AUTOPUBLISH": "true"}):
            with self.assertRaises(ValueError):
                run_article(self.studio, approved, self.cfg, self.state_path, "publish")
            with self.assertRaises(ValueError):
                run_article(self.studio, approved, self.cfg, self.state_path, "publish")
        self.studio.pending = False
        result = run_article(self.studio, approved, self.cfg, self.state_path, "verify")
        self.assertEqual(result["status"], "PUBLISHED_VERIFIED")
        self.assertEqual(self.studio.publishes, 1)
