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
from urllib.parse import urlparse, urljoin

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


def canonical_public_url(raw, base=STUDIO):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("No canonical article link observed")
    url = checked_dzen_url(urljoin(base, raw), article=True)
    return "https://dzen.ru" + urlparse(url).path.rstrip("/")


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


def load_config(path, mode):
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    if not cfg.get("verified_on") or not isinstance(cfg.get("expected_channel"), str) or not norm(cfg["expected_channel"]):
        raise ValueError("Live selector calibration and expected channel are required")
    keys = {
        "draft": ("channel", "new_article", "title", "body", "draft_saved"),
        "publish": ("channel", "title", "body", "publish", "publish_confirm",
                    "public_visibility", "published_link", "public_title", "public_body"),
        "verify": ("public_title", "public_body"),
    }[mode]
    selectors = cfg.get("selectors", {})
    if any(not isinstance(selectors.get(k), str) or not selectors[k].strip() for k in keys):
        raise ValueError("Incomplete calibrated selector map for " + mode)
    if mode != "verify":
        checked_dzen_url(cfg.get("home_url", STUDIO))
        if not isinstance(cfg.get("draft_url_pattern"), str) or not cfg["draft_url_pattern"]:
            raise ValueError("Calibrate a specific editor URL pattern before writing drafts")
        re.compile(cfg["draft_url_pattern"])
        if cfg.get("cover_stage", "editor") not in {"editor", "publish_dialog"}:
            raise ValueError("Unsupported cover stage")
        if selectors.get("preview_open") and not all(selectors.get(k) for k in ("preview_title", "preview_body", "preview_close")):
            raise ValueError("Incomplete preview calibration")
    if mode == "publish" and (not isinstance(cfg.get("expected_public_visibility"), str)
                              or not norm(cfg["expected_public_visibility"])):
        raise ValueError("Calibrate public audience before enabling publication")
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
    def __init__(self, page, cfg, public_page_factory=None):
        self.page = page
        self.cfg = cfg
        # Main supplies an anonymous second browser for public verification.
        self.public_page_factory = public_page_factory or page.context.new_page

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

    def verify_channel(self, *, editor=False):
        key = "editor_channel" if editor and self.cfg["selectors"].get("editor_channel") else "channel"
        actual = norm(self.control(key).inner_text())
        if actual != norm(self.cfg["expected_channel"]):
            raise ValueError("Unexpected Dzen channel; refusing to write")

    def verify_body(self, article, *, verify_cover=True):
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
        if article["cover_path"] and verify_cover:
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

    def check_draft_url(self, url):
        checked_dzen_url(url)
        # Require an operator-observed full path pattern; never accept Studio root/landing.
        path = urlparse(url).path
        home_path = urlparse(self.cfg.get("home_url", STUDIO)).path
        if path.rstrip("/") == home_path.rstrip("/") or not re.fullmatch(self.cfg["draft_url_pattern"], path):
            raise ValueError("URL is not a calibrated unique draft route")
        return url

    def upload_cover(self, article):
        # The digest prevents a changed local image from silently replacing the approved file.
        if hashlib.sha256(article["cover_path"].read_bytes()).hexdigest() != article["cover_digest"]:
            raise ValueError("Cover file changed after article digest")
        self.optional_click("cover_open")
        self.control("cover_input", hidden=True).set_input_files(str(article["cover_path"]))
        self.optional_click("cover_confirm")
        self.control("cover_preview")

    def verify_preview(self, article):
        # Only when calibrated: this is an editor preview control, not a publish action.
        if self.cfg["selectors"].get("preview_open"):
            self.control("preview_open").click()
            for key, expected in (("preview_title", article["title"]), ("preview_body", article["body_text"])):
                if norm(self.control(key).inner_text()) != expected:
                    raise ValueError("Preview content differs from article")
            self.control("preview_close").click()

    def create_draft(self, article):
        self.control("new_article").click()
        self.optional_click("article_type")
        self.verify_channel(editor=True)
        # The Dzen editor is reported to use two contenteditable controls.
        # Insert body first, then title: filling title can scroll the body out of view.
        self.paste_html(article)
        self.control("title").fill(article["title"])
        cover_in_editor = self.cfg.get("cover_stage", "editor") == "editor"
        if article["cover_path"] and cover_in_editor:
            self.upload_cover(article)
        self.verify_body(article, verify_cover=cover_in_editor)
        self.verify_preview(article)
        self.optional_click("save_draft")
        self.control("draft_saved")
        url = self.check_draft_url(self.page.url)
        # Reopen the saved route: the visible save badge alone is not proof of durability.
        self.page.goto(url, wait_until="domcontentloaded")
        self.check_draft_url(self.page.url)
        self.verify_channel(editor=True)
        self.verify_body(article, verify_cover=cover_in_editor)
        return url

    def submit_draft(self, article, draft_url, before_final):
        self.page.goto(self.check_draft_url(draft_url), wait_until="domcontentloaded")
        self.check_draft_url(self.page.url)
        self.verify_channel(editor=True)
        cover_in_editor = self.cfg.get("cover_stage", "editor") == "editor"
        self.verify_body(article, verify_cover=cover_in_editor)
        self.verify_preview(article)
        # Persist the attempt before any click that might publish.
        before_final()
        self.control("publish").click()
        # No automatic terms acceptance or uncalibrated modal dismissal.
        self.optional_click("public_visibility_select")
        if norm(self.control("public_visibility").inner_text()) != norm(self.cfg["expected_public_visibility"]):
            raise ValueError("Public audience selection could not be verified")
        if article["cover_path"] and not cover_in_editor:
            self.upload_cover(article)
        self.control("publish_confirm").click()
        # Some implementations land on the permalink, others show an article anchor.
        try:
            return canonical_public_url(self.page.url)
        except ValueError:
            link = self.control("published_link").get_attribute("href")
            return canonical_public_url(link, self.page.url)

    def verify_public(self, article, link):
        public = self.public_page_factory()
        try:
            public.goto(canonical_public_url(link), wait_until="domcontentloaded")
            if canonical_public_url(public.url) != canonical_public_url(link):
                raise ValueError("Public article redirected to a different URL")
            for key, expected in (("public_title", article["title"]), ("public_body", article["body_text"])):
                loc = public.locator(self.cfg["selectors"][key])
                loc.first.wait_for(state="visible", timeout=20000)
                if loc.count() != 1 or norm(loc.inner_text()) != expected:
                    raise ValueError("Public article verification failed: " + key)
        finally:
            public.close()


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
        if not previous or previous.get("account") != cfg["expected_channel"]:
            raise ValueError("Missing ledger record or account mismatch")
        if mode == "verify":
            if previous.get("status") == "PUBLISHED_VERIFIED":
                return previous
            if previous.get("status") != "PUBLISH_SUBMITTED_UNVERIFIED":
                raise ValueError("No known submitted permalink; reconcile in Studio without clicking publish")
            link = canonical_public_url(previous["candidate_url"])
        elif mode == "publish":
            if previous.get("status") != "DRAFT_VERIFIED":
                raise ValueError("A verified draft is required; uncertain writes must be reconciled manually")
            if not approved_for_publish(article):
                raise ValueError("Missing exact digest approval or live opt-in")
            link = studio.submit_draft(
                article, previous["draft_url"],
                lambda: mark(state_path, state, article, "PUBLISH_ATTEMPT_STARTED"))
            link = canonical_public_url(link)
            # Save the observed permalink immediately, before any potentially delayed moderation check.
            mark(state_path, state, article, "PUBLISH_SUBMITTED_UNVERIFIED", candidate_url=link)
        else:
            raise ValueError("Unknown mode")
        studio.verify_public(article, link)
        return mark(state_path, state, article, "PUBLISHED_VERIFIED", live_url=link)


def inspect_dom(page):
    """Read-only structural inventory of author-visible controls; no field values,
    cookies, tokens, network requests, or full logged-in HTML are exported."""
    checked_dzen_url(page.url)
    return page.evaluate(r"""() => [...document.querySelectorAll(
      'button,a[href],input,textarea,[contenteditable],[role="textbox"],h1,h2,article,main,[role="dialog"],[data-testid]'
    )].filter(e => e.getClientRects().length || e.type === 'file').map(e => ({
      tag: e.tagName.toLowerCase(), role: e.getAttribute('role'), type: e.getAttribute('type'),
      testid: e.getAttribute('data-testid'), id: e.id || null,
      aria: e.getAttribute('aria-label'), placeholder: e.getAttribute('placeholder'),
      editable: e.getAttribute('contenteditable'),
      href_path: e.tagName === 'A' && e.origin === location.origin ? e.pathname : null,
      classes: (e.getAttribute('class') || '').split(/\s+/).filter(Boolean).slice(0,8),
      label: e.tagName === 'BUTTON' ? (e.innerText || '').trim().slice(0,120) : null,
      css_candidates: [e.id ? "#" + CSS.escape(e.id) : null,
        e.hasAttribute("data-testid") ? "[data-testid=" + JSON.stringify(e.getAttribute("data-testid")) + "]" : null,
        e.hasAttribute("aria-label") ? e.tagName.toLowerCase() + "[aria-label=" + JSON.stringify(e.getAttribute("aria-label")) + "]" : null,
        e.tagName.toLowerCase(), ...(e.getAttribute('class') || '').split(/\s+/).filter(Boolean).slice(0,5).map(c => e.tagName.toLowerCase() + '.' + CSS.escape(c))
      ].filter(Boolean).map(selector => ({selector, count: document.querySelectorAll(selector).length}))
    }))""")
    

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["inspect", "digest", "draft", "publish", "verify"])
    p.add_argument("--article", type=Path)
    p.add_argument("--config", type=Path, default=Path("local/config.json"))
    p.add_argument("--profile", type=Path, default=Path("local/chromium-profile"))
    p.add_argument("--state", type=Path, default=Path("local/ledger.json"))
    p.add_argument("--headless", action="store_true", help="Use only after headed validation")
    p.add_argument("--inspect-url", default=STUDIO, help="Exact Dzen page to open for read-only inspection")
    p.add_argument("--inspect-output", type=Path, default=Path("local/dom-inventory.json"))
    args = p.parse_args()
    if args.mode == "digest":
        if not args.article:
            p.error("--article required")
        article = load_article(args.article)
        print(json.dumps({"content_id": article["content_id"], "sha256": article["sha256"]}))
        return
    from playwright.sync_api import sync_playwright
    cfg = None if args.mode == "inspect" else load_config(args.config, args.mode)
    if args.mode != "inspect" and not args.article:
        p.error("--article required")
    args.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(str(args.profile.resolve()),
                                                   headless=args.headless)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if args.mode != "verify":
                page.goto(checked_dzen_url(args.inspect_url if cfg is None else cfg.get("home_url", STUDIO)), wait_until="domcontentloaded")
            if args.mode == "inspect":
                if args.headless:
                    raise ValueError("Inspect requires interactive Chromium")
                captures = {}
                print("Sign in manually in this dedicated browser. Navigate to each Studio screen. Do not publish.")
                while True:
                    stage = input("Snapshot name (home/editor/saved/preview/dialog/public) or q to quit: ").strip()
                    if stage == "q":
                        break
                    if stage not in {"home", "editor", "saved", "preview", "dialog", "public"}:
                        print("Choose a listed stage.")
                        continue
                    page = ctx.pages[-1]
                    # Store DOM structure only in local inventory; never query cookies or storage.
                    url = checked_dzen_url(page.url)
                    captures[stage] = {"path": urlparse(url).path, "controls": inspect_dom(page)}
                    atomic_json(args.inspect_output, captures)
                    print(json.dumps({"stage": stage, "count": len(captures[stage]["controls"])}, ensure_ascii=False))
                return
            article = load_article(args.article)
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin="https://dzen.ru")
            # A separate non-persistent, unauthenticated browser checks that the link is public.
            public_browser = None
            def public_page():
                nonlocal public_browser
                if public_browser is None:
                    public_browser = pw.chromium.launch(headless=True)
                return public_browser.new_page()
            try:
                result = run_article(Studio(page, cfg, public_page), article, cfg, args.state, args.mode)
                print(json.dumps(result, ensure_ascii=False))
            finally:
                if public_browser:
                    public_browser.close()
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
