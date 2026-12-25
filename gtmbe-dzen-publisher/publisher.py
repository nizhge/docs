#!/usr/bin/env python3
"""Opt-in Dzen Studio publisher using Chromium and the public author UI.

The live editor's selectors must first be calibrated in an authorized browser.
Unknown UI, ambiguous controls, and uncertain writes always fail closed.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from html.parser import HTMLParser
from urllib.parse import urlparse

STUDIO = "https://dzen.ru/studio"
ALLOWED_TAGS = {"p", "h2", "h3", "ul", "ol", "li", "strong", "b", "em", "i",
                "blockquote", "code", "pre", "a", "br"}
BLOCK_TAGS = {"p", "h2", "h3", "li", "blockquote", "pre", "br"}


def norm(value):
    return " ".join(str(value).split())


def checked_dzen_url(url, *, article=False):
    p = urlparse(url)
    if p.scheme != "https" or p.hostname != "dzen.ru" or p.username or p.password or p.port:
        raise ValueError("Unexpected URL: expected https://dzen.ru")
    if article and not re.fullmatch(r"/a/[A-Za-z0-9_-]+/?", p.path):
        raise ValueError("Expected canonical Dzen article permalink")
    return url


class ArticleHTML(HTMLParser):
    """Reject active content, remote images, and unsupported formatting outright."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag not in ALLOWED_TAGS:
            raise ValueError("Unsupported article tag: " + tag)
        if tag in BLOCK_TAGS:
            self.parts.append(" ")
        for key, value in attrs:
            if not (tag == "a" and key == "href" and value and
                    urlparse(value).scheme == "https" and urlparse(value).hostname and
                    not urlparse(value).username and not urlparse(value).password):
                raise ValueError("Unsupported article HTML attribute")
        if tag != "br":
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag != "br":
            raise ValueError("Only br may be self-closing")
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "br":
            return
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("Unbalanced article HTML")
        if tag in BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        self.parts.append(data)

    def handle_comment(self, data):
        raise ValueError("HTML comments are not supported")

    def handle_decl(self, decl):
        raise ValueError("HTML declarations are not supported")

    def handle_pi(self, data):
        raise ValueError("HTML processing instructions are not supported")

    def plain(self):
        self.close()
        if self.stack:
            raise ValueError("Unbalanced article HTML")
        return norm("".join(self.parts))


def load_article(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("content_id", "title", "body_html"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError("Missing article field: " + key)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", data["content_id"]):
        raise ValueError("Invalid content_id")
    if data.get("origin") != "owner":
        raise ValueError("Only owner-origin or owner-authored adapted articles are eligible")
    title = norm(data["title"])
    parser = ArticleHTML()
    parser.feed(data["body_html"])
    plain = parser.plain()
    if not plain:
        raise ValueError("Empty article")
    cover = data.get("cover_file")
    cover_path = None
    cover_digest = None
    if cover:
        cover_path = (Path(path).resolve().parent / cover).resolve()
        if not cover_path.is_file() or cover_path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise ValueError("Cover must be a local JPG, PNG or WebP file")
        cover_digest = hashlib.sha256(cover_path.read_bytes()).hexdigest()
    digest = hashlib.sha256(json.dumps([title, data["body_html"], cover_digest],
                                      ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {**data, "title": title, "body_text": plain, "cover_path": cover_path,
            "cover_digest": cover_digest, "sha256": digest}


def load_config(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    if not cfg.get("verified_on") or not norm(cfg.get("expected_channel", "")):
        raise ValueError("Live selector calibration and expected channel are required")
    keys = ("channel", "new_article", "title", "body", "draft_saved", "publish",
            "published_link", "public_title", "public_body")
    if any(not isinstance(cfg.get("selectors", {}).get(k), str) or
           not cfg["selectors"][k].strip() for k in keys):
        raise ValueError("Incomplete calibrated selector map")
    return cfg


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".dzen-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def ledger_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"version": 1, "entries": {}}
        if state.get("version") != 1 or not isinstance(state.get("entries"), dict):
            raise ValueError("Invalid ledger")
        yield state


def mark(path, state, article, status, **extra):
    key = article["content_id"]
    previous = state["entries"].get(key, {})
    state["entries"][key] = {**previous, "content_id": key, "sha256": article["sha256"],
                             "status": status, "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(), **extra}
    atomic_json(path, state)
    return state["entries"][key]


def record_for(state, article):
    record = state["entries"].get(article["content_id"])
    if record and record.get("sha256") != article["sha256"]:
        raise ValueError("Article content changed for existing content_id; reconcile manually")
    return record


def approved_for_publish(article):
    return (article.get("approval_state") == "approved" and
            article.get("approved_sha256") == article["sha256"] and
            os.getenv("GTMBE_DZEN_AUTOPUBLISH") == "true")


class Studio:
    def __init__(self, page, cfg):
        self.page = page
        self.cfg = cfg

    def control(self, key, *, hidden=False):
        selector = self.cfg["selectors"].get(key)
        if not selector:
            raise ValueError("Missing calibrated selector: " + key)
        locator = self.page.locator(selector)
        locator.first.wait_for(state="attached" if hidden else "visible", timeout=15000)
        if locator.count() != 1:
            raise ValueError("Ambiguous control: " + key)
        checked_dzen_url(self.page.url)
        return locator

    def optional_click(self, key):
        if self.cfg["selectors"].get(key):
            self.control(key).click()

    def verify_channel(self):
        actual = norm(self.control("channel").inner_text())
        if actual != norm(self.cfg["expected_channel"]):
            raise ValueError("Unexpected Dzen channel; refusing to write")

    def verify_body(self, article):
        title = self.control("title")
        body = self.control("body")
        # Input, textarea, contenteditable, or text in the verified DOM.
        actual_title = title.evaluate("(e) => ('value' in e ? e.value : e.innerText)")
        actual_body = body.evaluate("(e) => ('value' in e ? e.value : e.innerText)")
        if norm(actual_title) != article["title"] or norm(actual_body) != article["body_text"]:
            raise ValueError("Editor text differs from article")
        # Verify requested link structure and formatted block tags, not just text.
        expected = self.page.evaluate("""html => {
          const d = new DOMParser().parseFromString(html, 'text/html');
          return [...d.querySelectorAll('h2,h3,ul,ol,blockquote,pre,a')].map(e =>
            [e.tagName, e.tagName === 'A' ? e.getAttribute('href') : '']);
        }""", article["body_html"])
        actual = body.evaluate("""e => [...e.querySelectorAll('h2,h3,ul,ol,blockquote,pre,a')].map(x =>
            [x.tagName, x.tagName === 'A' ? x.getAttribute('href') : ''])""")
        if actual != expected:
            raise ValueError("Formatting or links changed; inspect editor before proceeding")
        if article["cover_path"]:
            self.control("cover_preview")

    def paste_html(self, article):
        editor = self.control("body")
        editor.click()
        # Standard browser clipboard, no private editor API or injection of HTML into DOM.
        self.page.evaluate("""async ({html, text}) => {
          await navigator.clipboard.write([new ClipboardItem({
            'text/html': new Blob([html], {type:'text/html'}),
            'text/plain': new Blob([text], {type:'text/plain'})
          })]);
        }""", {"html": article["body_html"], "text": article["body_text"]})
        self.page.keyboard.press("ControlOrMeta+a")
        self.page.keyboard.press("ControlOrMeta+v")

    def create_draft(self, article):
        self.control("new_article").click()
        self.optional_click("article_type")
        self.control("title").fill(article["title"])
        self.paste_html(article)
        if article["cover_path"]:
            self.optional_click("cover_open")
            self.control("cover_input", hidden=True).set_input_files(str(article["cover_path"]))
            self.optional_click("cover_confirm")
        self.verify_body(article)
        self.optional_click("save_draft")
        self.control("draft_saved")
        # Do not accept generic Studio root as a unique draft URL.
        url = checked_dzen_url(self.page.url)
        if urlparse(url).path.rstrip("/") == "/studio":
            raise ValueError("No unique draft URL; manual reconciliation required")
        return url

    def publish_draft(self, article, draft_url, before_final):
        self.page.goto(checked_dzen_url(draft_url), wait_until="domcontentloaded")
        self.verify_channel()
        self.verify_body(article)
        # Persist the attempt before any click that might publish.
        before_final()
        self.control("publish").click()
        self.optional_click("publish_confirm")
        link = self.control("published_link").get_attribute("href")
        checked_dzen_url(link, article=True)
        # A second read-only page validates the canonical article, not a toast.
        public = self.page.context.new_page()
        try:
            public.goto(link, wait_until="domcontentloaded")
            checked_dzen_url(public.url, article=True)
            for key, expected in (("public_title", article["title"]), ("public_body", article["body_text"])):
                loc = public.locator(self.cfg["selectors"][key])
                loc.first.wait_for(state="visible", timeout=20000)
                if loc.count() != 1 or norm(loc.inner_text()) != expected:
                    raise ValueError("Public article verification failed: " + key)
        finally:
            public.close()
        return link


def run_article(studio, article, cfg, state_path, mode):
    with ledger_lock(state_path) as state:
        previous = record_for(state, article)
        if mode == "draft":
            if previous:
                return previous
            studio.verify_channel()
            mark(state_path, state, article, "DRAFT_ATTEMPT_STARTED", account=cfg["expected_channel"])
            draft = studio.create_draft(article)
            return mark(state_path, state, article, "DRAFT_VERIFIED", draft_url=draft)
        if not previous or previous.get("status") != "DRAFT_VERIFIED":
            raise ValueError("A verified draft is required; uncertain writes must be reconciled manually")
        if previous.get("account") != cfg["expected_channel"] or not approved_for_publish(article):
            raise ValueError("Account mismatch, missing approval/digest, or live opt-in")
        link = studio.publish_draft(
            article, previous["draft_url"],
            lambda: mark(state_path, state, article, "PUBLISH_ATTEMPT_STARTED"))
        return mark(state_path, state, article, "PUBLISHED_VERIFIED", live_url=link)


def inspect_dom(page):
    """Read-only structural inventory of author-visible controls; no field values,
    cookies, tokens, network requests, or full logged-in HTML are exported."""
    checked_dzen_url(page.url)
    return page.evaluate("""() => [...document.querySelectorAll(
      'button,a[role="button"],input,textarea,[contenteditable="true"],[role="textbox"]'
    )].filter(e => e.getClientRects().length || e.type === 'file').map(e => ({
      tag: e.tagName.toLowerCase(), role: e.getAttribute('role'), type: e.getAttribute('type'),
      testid: e.getAttribute('data-testid'), id: e.id || null,
      aria: e.getAttribute('aria-label'), placeholder: e.getAttribute('placeholder'),
      editable: e.getAttribute('contenteditable'),
      label: e.tagName === 'BUTTON' ? (e.innerText || '').trim().slice(0,120) : null
    }))""")
    

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["inspect", "digest", "draft", "publish"])
    p.add_argument("--article", type=Path)
    p.add_argument("--config", type=Path, default=Path("local/config.json"))
    p.add_argument("--profile", type=Path, default=Path("local/chromium-profile"))
    p.add_argument("--state", type=Path, default=Path("local/ledger.json"))
    p.add_argument("--headless", action="store_true", help="Use only after headed validation")
    args = p.parse_args()
    if args.mode == "digest":
        if not args.article:
            p.error("--article required")
        article = load_article(args.article)
        print(json.dumps({"content_id": article["content_id"], "sha256": article["sha256"]}))
        return
    from playwright.sync_api import sync_playwright
    args.profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(str(args.profile.resolve()),
                                                   headless=args.headless)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(STUDIO, wait_until="domcontentloaded")
            if args.mode == "inspect":
                if args.headless:
                    raise ValueError("Inspect requires interactive Chromium")
                input("Sign in if needed and navigate to the intended Studio screen, then press Enter here.")
                # Operator may have opened a new tab during login.
                page = ctx.pages[-1]
                print(json.dumps(inspect_dom(page), ensure_ascii=False, indent=2))
                return
            if not args.article:
                p.error("--article required")
            cfg = load_config(args.config)
            article = load_article(args.article)
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin="https://dzen.ru")
            result = run_article(Studio(page, cfg), article, cfg, args.state, args.mode)
            print(json.dumps(result, ensure_ascii=False))
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
