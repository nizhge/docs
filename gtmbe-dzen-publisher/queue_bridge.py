#!/usr/bin/env python3
"""Connect the owner-controlled GTMBE article inbox to the Dzen publisher.

Default mode plans only; explicit draft/publish/verify runs process at most one
article. Never turn a Threads short post or unapproved sourced claim into a
published Dzen article automatically. No scheduling or account changes here.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from publisher import atomic_json, canonical_public_url, ledger_lock, load_article

ROOT = Path(__file__).resolve().parent


def load_inbox(inbox):
    records = {}
    for path in sorted(Path(inbox).glob("*.json")):
        article = load_article(path)
        key = article["content_id"]
        if key in records:
            raise ValueError("Duplicate content_id in queue: " + key)
        records[key] = (path, article)
    return records


def queue_plan(records, state):
    plan = []
    for key, (_, article) in records.items():
        entry = state["entries"].get(key)
        status = entry.get("status") if entry else None
        approved = (article.get("approval_state") == "approved" and
                    article.get("approved_sha256") == article["sha256"])
        if entry and entry.get("sha256") != article["sha256"]:
            action = "CONTENT_CHANGED_RECONCILE"
        elif not entry:
            action = "DRAFT_REQUIRED"
        elif status == "DRAFT_VERIFIED":
            action = "PUBLISH_READY" if approved else "AWAITING_APPROVAL"
        elif status == "PUBLISH_SUBMITTED_UNVERIFIED":
            action = "VERIFY_REQUIRED"
        elif status == "PUBLISHED_VERIFIED":
            action = "DONE"
        else:
            action = "MANUAL_RECONCILIATION_REQUIRED"
        plan.append({"content_id": key, "sha256": article["sha256"], "action": action,
                     "ledger_status": status, "approval_matches": approved})
    return plan


def receipt_list(state):
    """Platform receipts for the master content table; never report a candidate
    link as published. updated_at is ledger time, not the provider's publish time."""
    receipts = []
    for key, entry in sorted(state["entries"].items()):
        status = entry.get("status")
        receipt = {"content_id": key, "platform": "dzen", "workflow_status": status,
                   "article_sha256": entry.get("sha256"), "updated_at": entry.get("updated_at")}
        if status == "PUBLISHED_VERIFIED":
            url = canonical_public_url(entry["live_url"])
            receipt.update({"live_url": url, "provider_post_id": url.rsplit("/",1)[-1],
                            "verified_at": entry.get("updated_at")})
        elif status == "PUBLISH_SUBMITTED_UNVERIFIED":
            receipt["candidate_url"] = canonical_public_url(entry["candidate_url"])
        receipts.append(receipt)
    return receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["plan", "draft", "publish", "verify"], default="plan")
    parser.add_argument("--inbox", type=Path, default=ROOT / "local" / "inbox")
    parser.add_argument("--state", type=Path, default=ROOT / "local" / "ledger.json")
    parser.add_argument("--profile", type=Path, default=ROOT / "local" / "chromium-profile")
    parser.add_argument("--config", type=Path, default=ROOT / "local" / "config.json")
    parser.add_argument("--receipts", type=Path, default=ROOT / "local" / "master-receipts.json")
    parser.add_argument("--content-id")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    if args.receipts.resolve() == args.state.resolve() or args.receipts.resolve().parent == args.inbox.resolve():
        parser.error("Receipt output cannot overwrite ledger or article inbox")
    records = load_inbox(args.inbox)
    with ledger_lock(args.state) as state:
        plan = queue_plan(records, state)
        atomic_json(args.receipts, {"receipts": receipt_list(state)})
    if args.mode == "plan":
        print(json.dumps({"mode":"plan","items":plan}, ensure_ascii=False))
        return 0
    wanted = {"draft":"DRAFT_REQUIRED","publish":"PUBLISH_READY","verify":"VERIFY_REQUIRED"}[args.mode]
    selected = next((row for row in plan if row["action"] == wanted and
                     (not args.content_id or row["content_id"] == args.content_id)), None)
    if selected is None:
        print(json.dumps({"mode":args.mode,"status":"NO_ELIGIBLE_ITEM"}))
        return 0
    if args.mode == "publish" and os.getenv("GTMBE_DZEN_AUTOPUBLISH") != "true":
        parser.error("Publishing requires explicit GTMBE_DZEN_AUTOPUBLISH=true live opt-in")
    path, _ = records[selected["content_id"]]
    command = [sys.executable, str(ROOT/"publisher.py"), args.mode, "--article", str(path),
               "--state", str(args.state), "--profile", str(args.profile), "--config", str(args.config)]
    if args.headless:
        command.append("--headless")
    # Publisher repeats digest, identity and ledger guards under its own lock.
    result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    with ledger_lock(args.state) as state:
        atomic_json(args.receipts, {"receipts": receipt_list(state)})
        record = state["entries"].get(selected["content_id"], {})
    print(json.dumps({"mode":args.mode,"content_id":selected["content_id"],
                      "ledger_status":record.get("status"),"exit_code":result.returncode},
                     ensure_ascii=False))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
