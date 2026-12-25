#!/usr/bin/env python3
"""One safe, bounded tick of the Mac 24/7 GTMBE Dzen runner.

Run from a per-user macOS LaunchAgent. The default is MONITOR, which only
checks the existing network route and reads the owner's article queue.
Never modifies VPN settings, routes, firewall, proxy, or power settings.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import http.client
import json
import os
from pathlib import Path
import ssl
import signal
import subprocess
import sys

from publisher import atomic_json, ledger_lock
from queue_bridge import load_inbox, queue_plan, receipt_list

ROOT = Path(__file__).resolve().parent
DEFAULT = {
    "version": 1, "mode": "monitor", "draft_calibrated": False,
    "live_e2e_verified": False, "live_enabled": False, "headless_verified": False,
}


def utcnow():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def probe(host, request_path, timeout=10, connection_factory=http.client.HTTPSConnection):
    """TLS-verified, read-only reachability test using the OS route.
    It is not proof of the browser's auth, egress IP or actual editor access.
    Never follows redirects, changes network settings or consumes articles.
    """
    conn = None
    try:
        conn = connection_factory(host, 443, timeout=timeout, context=ssl.create_default_context())
        conn.request("GET", request_path, headers={"User-Agent": "GTMBE-network-health/1.0"})
        response = conn.getresponse()
        return {"host":host, "http_status":response.status, "reachable":200 <= response.status < 400}
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        return {"host":host, "reachable":False, "error_type":type(exc).__name__}
    finally:
        if conn is not None:
            conn.close()


def load_settings(path):
    if not path.exists():
        return dict(DEFAULT)
    raw = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(raw, dict) or raw.get("version") != 1 or raw.get("mode") not in {"monitor","draft","live"}:
        raise ValueError("Invalid runner settings; refusing to execute")
    settings = {**DEFAULT, **raw}
    if any(type(settings[k]) is not bool for k in ("draft_calibrated","live_e2e_verified","live_enabled","headless_verified")):
        raise ValueError("Invalid runner flags; refusing to execute")
    return settings


def choose_action(plan, settings):
    mode = settings["mode"]
    if mode == "monitor":
        return None
    if not settings["draft_calibrated"]:
        return None
    if mode == "live":
        if not (settings["live_enabled"] and settings["live_e2e_verified"]):
            return None
        # Verification of a known submitted link is always read-only.
        for action, target in (("verify","VERIFY_REQUIRED"),("publish","PUBLISH_READY")):
            for row in plan:
                if row["action"] == target:
                    return action,row["content_id"]
    for row in plan:
        if row["action"] == "DRAFT_REQUIRED":
            return "draft",row["content_id"]
    return None


def run_bounded(command, *, env, stdout, stderr, timeout, check):
    """Terminate only the newly started private worker process group on timeout.
    Otherwise queue_bridge's publisher subprocess could outlive its parent."""
    with subprocess.Popen(command, env=env, stdout=stdout, stderr=stderr,
                          start_new_session=True) as child:
        try:
            code=child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid,signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
            raise
        if check and code:
            raise subprocess.CalledProcessError(code,command)
        return subprocess.CompletedProcess(command,code)


def run_tick(local, *, probe_func=probe, runner=run_bounded):
    local = Path(local).resolve()
    local.mkdir(parents=True, exist_ok=True, mode=0o700)
    status_path = local/"runner-status.json"
    # Multiple launch intervals or manual runs must not overlap.
    with (local/"runner.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status":"BUSY", "at":utcnow()}
        settings = load_settings(local/"runner.json")
        inbox_path=local/"inbox"
        state_path=local/"ledger.json"
        receipt_path=local/"master-receipts.json"
        records=load_inbox(inbox_path)
        with ledger_lock(state_path) as state:
            plan=queue_plan(records,state)
            atomic_json(receipt_path,{"receipts":receipt_list(state)})
        dzen=probe_func("dzen.ru","/studio")
        vk=probe_func("vk.com","/")
        report={"at":utcnow(),"mode":settings["mode"],"network":{"dzen":dzen,"vk":vk},
                "pending":len([p for p in plan if p["action"]!="DONE"]),
                "planned_actions":[{"content_id":p["content_id"],"action":p["action"]} for p in plan]}
        action=choose_action(plan,settings)
        if not dzen.get("reachable"):
            report["status"]="DEFERRED_NETWORK"
        elif settings["mode"]=="monitor":
            report["status"]="MONITOR_ONLY"
        elif action is None:
            report["status"]="NO_ELIGIBLE_ACTION_OR_LIVE_NOT_ENABLED"
        else:
            mode,content_id=action
            cmd=[sys.executable,str(ROOT/"queue_bridge.py"),"--mode",mode,
                 "--content-id",content_id,"--inbox",str(inbox_path),
                 "--config",str(local/"config.json"),"--state",str(state_path),
                 "--profile",str(local/"chromium-profile"),"--receipts",str(receipt_path)]
            if settings["headless_verified"]:
                cmd.append("--headless")
            # Automatic writes require separately validated browser + exact per-article approval.
            # A live flag here is not a user's approval of a particular article.
            env=os.environ.copy()
            env.pop("GTMBE_DZEN_AUTOPUBLISH",None)
            if mode=="publish" and settings["live_enabled"] and settings["live_e2e_verified"]:
                env["GTMBE_DZEN_AUTOPUBLISH"]="true"
            # Persist the runner's status before starting a child; publisher handles writes atomically.
            report.update({"status":"RUNNING_ACTION","action":mode,"content_id":content_id})
            atomic_json(status_path,report)
            try:
                # Child is bounded by the OS process timeout; unknown attempt state remains in the ledger.
                result=runner(cmd,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=240,check=False)
                report.update({"status":"ACTION_FINISHED" if result.returncode==0 else "ACTION_REQUIRES_CHECK",
                               "exit_code":result.returncode})
            except subprocess.TimeoutExpired:
                report["status"]="ACTION_TIMEOUT_CHECK_LEDGER"
            except OSError as exc:
                report.update({"status":"ACTION_START_FAILED","error_type":type(exc).__name__})
            # The ledger is source of truth; do not automatically clear or retry uncertain attempts.
            with ledger_lock(state_path) as state:
                entry=state["entries"].get(content_id,{})
                report["ledger_status"]=entry.get("status")
                atomic_json(receipt_path,{"receipts":receipt_list(state)})
        report["finished_at"]=utcnow()
        atomic_json(status_path,report)
        return report


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--local",type=Path,default=ROOT/"local")
    args=ap.parse_args()
    try:
        report=run_tick(args.local)
        # Compact status only. Never log auth, article bodies or browser dumps.
        print(json.dumps({"at":report.get("at"),"mode":report.get("mode"),"status":report["status"]},ensure_ascii=False))
        return 0
    except Exception as exc:
        # Fail closed, preserve the durable ledger and avoid logging potentially sensitive exception messages.
        atomic_json(args.local/"runner-status.json",{"at":utcnow(),"status":"RUNNER_ERROR","error_type":type(exc).__name__})
        print(json.dumps({"status":"RUNNER_ERROR","error_type":type(exc).__name__}))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
