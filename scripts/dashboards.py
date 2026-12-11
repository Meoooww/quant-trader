"""Manage independent, read-only dashboard LaunchAgents on this Mac."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.runtime_paths import PATHS, ROOT

SERVICES = {
    "cross": ("cross-dashboard", "serve_cross_dashboard.py", []),
    "daily": ("daily-dashboard", "serve_daily_dashboard.py", []),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "install", "start", "restart", "status"))
    parser.add_argument("services", nargs="*", metavar="{cross,daily}")
    args = parser.parse_args()
    args.services = args.services or list(SERVICES)
    if any(name not in SERVICES for name in args.services):
        parser.error("服务名称只能是 cross 或 daily")
    domain = f"gui/{os.getuid()}"
    for name in args.services:
        service, script, extra = SERVICES[name]
        label = "local.quant-trader." + service
        job = domain + "/" + label
        current = subprocess.run(["launchctl", "print", job], capture_output=True, text=True)
        if args.action not in ("plan", "install") and current.returncode not in (0, 113):
            raise RuntimeError(current.stderr.strip() or "无法确认后台服务状态")
        if args.action == "status":
            print(name, next((line.strip() for line in current.stdout.splitlines() if "state =" in line), "未加载"))
            continue
        spec = dict(Label=label, WorkingDirectory=str(ROOT), RunAtLoad=True, KeepAlive=True,
                    ProgramArguments=[str(ROOT.parent/".venv/bin/python"), str(ROOT/"scripts"/script), *extra],
                    EnvironmentVariables={"PYTHONPATH": str(ROOT/"src"), "PYTHONUNBUFFERED": "1"},
                    ThrottleInterval=30, ExitTimeOut=20,
                    StandardOutPath=str(PATHS.logs/(service+".stdout.log")),
                    StandardErrorPath=str(PATHS.logs/(service+".stderr.log")))
        folder = PATHS.service(service, "main")
        folder.mkdir(parents=True, exist_ok=True)
        PATHS.logs.mkdir(parents=True, exist_ok=True)
        preview = folder/(label+".plist")
        preview.write_bytes(plistlib.dumps(spec))
        if args.action == "plan":
            print(preview)
            continue
        if current.returncode == 0 and args.action == "start":
            print(name, "已加载")
            continue
        installed = Path.home()/"Library/LaunchAgents"/preview.name
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_bytes(preview.read_bytes())
        if args.action == "install":
            print(name, "登录启动配置已写入")
            continue
        if current.returncode == 0:
            subprocess.run(["launchctl", "bootout", job], check=True)
        # launchd can acknowledge bootout before its old service is fully removed.
        for attempt in range(20):
            loaded = subprocess.run(["launchctl", "bootstrap", domain, str(installed)], capture_output=True, text=True)
            if loaded.returncode == 0:
                break
            if loaded.returncode != 141 or attempt == 19:
                raise RuntimeError(loaded.stderr.strip())
            time.sleep(0.5)
        print(name, "已加载")


if __name__ == "__main__":
    main()
