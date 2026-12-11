"""Manage the macOS user LaunchAgent for the cross-platform demo watcher."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.runtime_paths import PATHS, ROOT

RUN = PATHS.cross_watch
LABEL = "local.quant-trader.cross-spot-demo"
DOMAIN = f"gui/{os.getuid()}"
JOB = DOMAIN + "/" + LABEL
DASH = "local.quant-trader.cross-dashboard"
AGENTS = Path.home() / "Library/LaunchAgents"


def inspect(label):
    return subprocess.run(["launchctl","print",DOMAIN+"/"+label],capture_output=True,text=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=("plan","start","status","stop"))
    action = parser.parse_args().action
    if action == "status":
        for label, name in ((LABEL,"盯盘"),(DASH,"看板")):
            job = inspect(label)
            print(name, next((line.strip() for line in job.stdout.splitlines() if "state =" in line),"未加载"))
        path = RUN / "status.json"
        if path.exists():
            print(json.dumps(json.loads(path.read_text()),indent=2,ensure_ascii=False))
        return
    if action == "stop":
        for label in (LABEL,DASH):
            if inspect(label).returncode == 0:
                subprocess.run(["launchctl","bootout",DOMAIN+"/"+label],check=True)
            (AGENTS/(label+".plist")).unlink(missing_ok=True)
        return
    RUN.mkdir(parents=True,exist_ok=True)
    logs = PATHS.logs
    logs.mkdir(parents=True,exist_ok=True)
    spec = dict(Label=LABEL,WorkingDirectory=str(ROOT),RunAtLoad=True,KeepAlive=True,
                ProgramArguments=["/usr/bin/caffeinate","-i",str(ROOT.parent/".venv/bin/python"),
                                  "-m","quant_trader.execution.cross_watch"],
                EnvironmentVariables={"PYTHONPATH":str(ROOT/"src"),"PYTHONUNBUFFERED":"1"},
                ExitTimeOut=90,ThrottleInterval=30,
                StandardErrorPath=str(logs/"cross-watch.stderr.log"),
                StandardOutPath=str(logs/"cross-watch.stdout.log"))
    dash = dict(Label=DASH,RunAtLoad=True,KeepAlive=True,ThrottleInterval=30,
                ProgramArguments=[str(ROOT.parent/".venv/bin/python"),str(ROOT/"scripts/serve_cross_dashboard.py")],
                StandardErrorPath=str(logs/"cross-dashboard.stderr.log"))
    for folder, config in ((RUN,spec),(PATHS.service("cross-dashboard","main"),dash)):
        folder.mkdir(parents=True,exist_ok=True)
        label = config["Label"]
        preview = folder/(label+".plist")
        preview.write_bytes(plistlib.dumps(config))
        if action == "plan":
            print(preview)
        elif inspect(label).returncode != 0:
            AGENTS.mkdir(parents=True,exist_ok=True)
            installed = AGENTS/preview.name
            installed.write_bytes(preview.read_bytes())
            subprocess.run(["launchctl","bootstrap",DOMAIN,str(installed)],check=True)
    if action == "start":
        print("跨平台盯盘和看板已加载：http://127.0.0.1:18766/")


if __name__ == "__main__":
    main()
