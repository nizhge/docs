#!/usr/bin/env python3
"""Prepare a local per-user LaunchAgent plist, without altering VPN or system files."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import sys

from mac_runner import DEFAULT

ROOT=Path(__file__).resolve().parent
LABEL="com.gtmbe.dzen.runner"


def prepare(local, python=sys.executable, interval=300):
    local=Path(local).resolve()
    local.mkdir(parents=True,exist_ok=True,mode=0o700)
    for name in ("inbox","logs","launchagents"):
        (local/name).mkdir(exist_ok=True,mode=0o700)
    runner=local/"runner.json"
    if not runner.exists():
        runner.write_text(json.dumps(DEFAULT,indent=2)+"\n",encoding="utf8")
        os.chmod(runner,0o600)
    config=local/"config.json"
    if not config.exists():
        shutil.copyfile(ROOT/"config.example.json",config)
        os.chmod(config,0o600)
    plist=local/"launchagents"/(LABEL+".plist")
    data={
        "Label":LABEL,
        "ProgramArguments":[str(Path(python).absolute()),str(ROOT/"mac_runner.py"),"--local",str(local)],
        "WorkingDirectory":str(ROOT),
        "RunAtLoad":True,
        "StartInterval":interval,
        "ProcessType":"Background",
        "StandardOutPath":str(local/"logs"/"runner.out.log"),
        "StandardErrorPath":str(local/"logs"/"runner.err.log"),
    }
    plist.write_bytes(plistlib.dumps(data,sort_keys=False))
    return plist


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--local",type=Path,default=ROOT/"local")
    ap.add_argument("--interval",type=int,default=300)
    args=ap.parse_args()
    if args.interval<60:
        ap.error("Interval must be at least 60 seconds")
    path=prepare(args.local,interval=args.interval)
    print(json.dumps({"plist":str(path),"label":LABEL,"interval_seconds":args.interval,
                      "mode":"existing settings preserved; new setup monitor-only"}))


if __name__=="__main__":
    main()
