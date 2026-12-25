"use strict";
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const { inventory, isDzen } = require("../inspect_browser.cjs");
(async()=>{
  const browser = await chromium.launch({headless:true});
  try{
    const page = await browser.newPage();
    await page.route("**/*", r=>{
      if (!isDzen(r.request().url())) return r.abort();
      return r.fulfill({contentType:"text/html",body:'<article><h1>Fixture</h1><button id="create">Create</button><div contenteditable="true" data-testid="editor"></div><input value="DO_NOT_EXPORT"><a href="/a/example?secret=DO_NOT_EXPORT">Article</a></article>'});
    });
    await page.goto("https://dzen.ru/studio");
    const controls=await inventory(page);
    assert(controls.some(x=>x.id==="create" && x.css_candidates.some(y=>y.selector==="#create" && y.count===1)));
    assert(controls.some(x=>x.testid==="editor"));
    assert(controls.some(x=>x.href_path==="/a/example"));
    assert(!JSON.stringify(controls).includes("DO_NOT_EXPORT"));
    assert(!isDzen("https://dzen.ru.evil/"));
    console.log("Node Chromium inventory fixture passed");
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
