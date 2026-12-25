#!/usr/bin/env node
"use strict";
// Read-only DOM calibration for the dedicated GTMBE author profile.
// Sign-in, channel selection and opening editor screens are done by the operator.
// No existing Chrome data, cookies, tokens, network traffic, or field values are read.
const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline/promises");
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || "playwright");

const STAGES = new Set(["home", "editor", "saved", "preview", "dialog", "public"]);
function isDzen(raw) {
  try {
    const u = new URL(raw);
    return u.origin === "https://dzen.ru" && !u.username && !u.password;
  } catch { return false; }
}

async function inventory(page) {
  if (!isDzen(page.url())) throw new Error("Open a Dzen Studio page first");
  return page.evaluate(() => Array.from(document.querySelectorAll(
    'button,a[href],input,textarea,[contenteditable],[role="textbox"],h1,h2,article,main,[role="dialog"],[data-testid]'
  )).filter(e => e.getClientRects().length || e.type === "file").map(e => {
    const tag = e.tagName.toLowerCase();
    const classes = (e.getAttribute("class") || "").split(/\s+/).filter(Boolean).slice(0,8);
    const testid = e.getAttribute("data-testid");
    const aria = e.getAttribute("aria-label");
    const selectors = [
      e.id ? "#" + CSS.escape(e.id) : null,
      testid !== null ? "[data-testid=" + JSON.stringify(testid) + "]" : null,
      aria !== null ? tag + "[aria-label=" + JSON.stringify(aria) + "]" : null,
      tag, ...classes.slice(0,5).map(c => tag + "." + CSS.escape(c))
    ].filter(Boolean).map(selector => {
      try { return {selector, count: document.querySelectorAll(selector).length}; }
      catch { return null; }
    }).filter(Boolean);
    return {
      tag, role:e.getAttribute("role"), type:e.getAttribute("type"),
      testid, id:e.id || null, aria, placeholder:e.getAttribute("placeholder"),
      editable:e.getAttribute("contenteditable"),
      // Only same-origin paths, without query strings or fragments.
      href_path:tag === "a" && e.origin === location.origin ? e.pathname : null,
      classes, label:tag === "button" ? (e.innerText || "").trim().slice(0,120) : null,
      css_candidates:selectors
    };
  }));
}

async function main() {
  const local = path.resolve(process.argv[2] || "local");
  fs.mkdirSync(local, {recursive:true, mode:0o700});
  const profile = path.join(local,"chromium-profile");
  fs.mkdirSync(profile, {recursive:true, mode:0o700});
  const output = path.join(local,"dom-inventory.json");
  let captures = {};
  if (fs.existsSync(output)) captures = JSON.parse(fs.readFileSync(output,"utf8"));
  const ctx = await chromium.launchPersistentContext(profile,{headless:false});
  const rl = readline.createInterface({input:process.stdin,output:process.stdout});
  try {
    const page = ctx.pages()[0] || await ctx.newPage();
    await page.goto("https://dzen.ru/studio",{waitUntil:"domcontentloaded",timeout:30000});
    console.log("Dedicated Chromium: sign into your intended Dzen account manually.");
    console.log("Do not publish. Navigate to each screen and enter its name here.");
    for (;;) {
      const stage = (await rl.question("Snapshot (home/editor/saved/preview/dialog/public), or q: ")).trim();
      if (stage === "q") break;
      if (!STAGES.has(stage)) { console.log("Choose a listed stage."); continue; }
      const tabs = ctx.pages();
      const active = tabs[tabs.length-1];
      if (!active || !isDzen(active.url())) {
        console.log("Finish sign-in and navigate to Dzen Studio first."); continue;
      }
      const pathName = new URL(active.url()).pathname;
      captures[stage] = {path:pathName,controls:await inventory(active)};
      const temp = output + ".tmp";
      fs.writeFileSync(temp,JSON.stringify(captures,null,2),{encoding:"utf8",mode:0o600});
      fs.renameSync(temp,output);
      console.log(JSON.stringify({stage,controls:captures[stage].controls.length}));
    }
  } finally {
    rl.close();
    await ctx.close();
  }
}
module.exports={inventory,isDzen};
if (require.main === module) main().catch(err=>{console.error(err.message);process.exitCode=1;});
