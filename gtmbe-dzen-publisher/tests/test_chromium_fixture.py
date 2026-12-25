"""Offline, synthetic Studio UI. This is not the real Dzen DOM."""
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from publisher import Studio, inspect_dom, load_article, run_article
from playwright.sync_api import sync_playwright

HOME = """<!doctype html><div id=channel>GTMBE</div>
<button id=new onclick="location.href='/studio/editor/fixture'">New article</button>"""
EDITOR = """<!doctype html><div id=channel>GTMBE</div>
<input id=title><div id=body contenteditable=true style='min-height:80px;border:1px solid'></div>
<input type=file id=cover hidden><img id=cover-preview hidden style="width:60px;height:60px">
<button id=preview>Preview</button>
<div id=preview-dialog hidden><h1 id=preview-title></h1><article id=preview-body></article><button id=preview-close>Close</button></div>
<button id=save>Save draft</button><div id=saved hidden>Saved</div>
<button id=publish>Publish</button><div id=audience hidden>Everyone</div><button id=confirm hidden>Confirm publication</button>
<script>
const title=document.querySelector('#title'), body=document.querySelector('#body');
const existing=JSON.parse(localStorage.getItem('draft') || 'null');
const cover=document.querySelector('#cover-preview');
if(existing){
    title.value=existing.title;body.innerHTML=existing.html;document.querySelector('#saved').hidden=false;
    if(existing.cover){cover.src=existing.cover;cover.hidden=false;}
}
document.querySelector('#cover').onchange=(event)=>{
    const reader=new FileReader();
    reader.onload=()=>{cover.src=reader.result;cover.hidden=false;};
    reader.readAsDataURL(event.target.files[0]);
};
document.querySelector('#preview').onclick=()=>{
    document.querySelector('#preview-title').innerText=title.value;
    document.querySelector('#preview-body').innerHTML=body.innerHTML;
    document.querySelector('#preview-dialog').hidden=false;
};
document.querySelector('#preview-close').onclick=()=>document.querySelector('#preview-dialog').hidden=true;
document.querySelector('#save').onclick=()=>{
    localStorage.setItem('draft',JSON.stringify({title:title.value,html:body.innerHTML,cover:cover.src}));
    document.querySelector('#saved').hidden=false;
};
document.querySelector('#publish').onclick=()=>{document.querySelector('#confirm').hidden=false;document.querySelector('#audience').hidden=false;};
document.querySelector('#confirm').onclick=()=>location.href='/studio/result';
</script>"""
RESULT = """<!doctype html><a id=published href='https://dzen.ru/a/fixture'>Article</a>"""
PUBLIC = """<!doctype html><h1>Fixture title</h1><article>Hello world.</article>"""


class ChromiumFixtureTest(unittest.TestCase):
    def test_full_flow(self):
        cfg = {"expected_channel": "GTMBE", "verified_on": "synthetic fixture only", "draft_url_pattern": r"/studio/editor/[^/]+", "expected_public_visibility": "Everyone",
               "selectors": {"channel": "#channel", "new_article": "#new", "title": "#title",
                             "body": "#body", "save_draft": "#save", "draft_saved": "#saved",
                             "cover_input":"#cover", "cover_preview":"#cover-preview",
                             "preview_open":"#preview", "preview_title":"#preview-title",
                             "preview_body":"#preview-body","preview_close":"#preview-close",
                             "publish": "#publish", "publish_confirm": "#confirm", "public_visibility": "#audience",
                             "published_link": "#published", "public_title": "h1", "public_body": "article"}}
        pages = {"/studio": HOME, "/studio/editor/fixture": EDITOR, "/studio/result": RESULT, "/a/fixture": PUBLIC}
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context()
            # All requests are fulfilled locally from fixtures or aborted. No real Dzen traffic.
            def route(r):
                u = urlparse(r.request.url)
                if u.scheme == "https" and u.hostname == "dzen.ru" and u.path in pages:
                    r.fulfill(status=200, content_type="text/html", body=pages[u.path])
                else:
                    r.abort()
            ctx.route("**/*", route)
            ctx.grant_permissions(["clipboard-read","clipboard-write"], origin="https://dzen.ru")
            page = ctx.new_page()
            page.goto("https://dzen.ru/studio")
            self.assertTrue(any(x.get("id")=="new" for x in inspect_dom(page)))
            (Path(tmp)/"cover.png").write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jQ6sAAAAASUVORK5CYII="))
            source = Path(tmp)/"article.json"
            source.write_text(json.dumps({"content_id":"fixture", "origin":"owner",
                                         "title":"Fixture title", "body_html":"<p>Hello world.</p>", "cover_file":"cover.png"}))
            article=load_article(source)
            ledger=Path(tmp)/"ledger.json"
            studio=Studio(page,cfg)
            result=run_article(studio,article,cfg,ledger,"draft")
            self.assertEqual(result["status"],"DRAFT_VERIFIED")
            self.assertEqual(page.url,"https://dzen.ru/studio/editor/fixture")
            self.assertTrue(page.locator("#cover-preview").is_visible())
            approved={**article,"approval_state":"approved","approved_sha256":article["sha256"]}
            with patch.dict(os.environ, {"GTMBE_DZEN_AUTOPUBLISH":"true"}):
                result=run_article(studio,approved,cfg,ledger,"publish")
            self.assertEqual(result["status"],"PUBLISHED_VERIFIED")
            self.assertEqual(result["live_url"],"https://dzen.ru/a/fixture")
            browser.close()
