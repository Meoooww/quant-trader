"""Shared macOS service lifecycle; restart preserves installed run parameters."""
import argparse
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time

from quant_trader.runtime_paths import PATHS, ROOT
from quant_trader.settings import DEFAULT_CONFIG, DIGEST_CONFIG, IPO_CONFIG

# name: launchd label suffix, runtime directory, log prefix, Python arguments
SERVICES = {
    "basis": ("okx-demo-watch", "basis-watch", "okx-watch", ["-m", "quant_trader.execution.basis_watch"]),
    "cross": ("cross-spot-demo", "cross-watch", "cross-watch", ["-m", "quant_trader.execution.cross_watch"]),
    "daily": ("daily-digest", "daily-digest", "daily-digest", ["-m", "quant_trader", "daily-digest", "watch"]),
    "ipo": ("ipo-watch", "ipo-watch", "ipo-watch", ["-m", "quant_trader", "ipo-watch", "watch"]),
    "ipo2": ("ipo-watch2", "ipo-watch2", "ipo-watch2", ["-m", "quant_trader", "ipo-watch2", "watch"]),
    "mac-notes": ("mac-notes", "mac-notes", "mac-notes", ["-m", "quant_trader", "mac-notes", "watch"]),
    "cross-dashboard": ("cross-dashboard", "cross-dashboard", "cross-dashboard", [str(ROOT / "scripts/serve_cross_dashboard.py")]),
    "daily-dashboard": ("daily-dashboard", "daily-dashboard", "daily-dashboard", [str(ROOT / "scripts/serve_daily_dashboard.py")]),
}


def launch(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def checked(result):
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "launchctl failed")


def specification(name, args):
    suffix, directory, log, command = SERVICES[name]
    command = [sys.executable, *command]
    env = {"PYTHONPATH": str(ROOT / "src"), "PYTHONUNBUFFERED": "1"}
    if name in {"basis", "cross"}:
        command = ["/usr/bin/caffeinate", "-i", *command]
    if name == "basis":
        if not 0 < args.days <= 60:
            raise ValueError("--days 需大于零且不超过 60")
        command += ["--until", str(int(time.time() + args.days * 86400)), "--contract", args.contract]
    if name in {"daily", "ipo", "ipo2", "mac-notes"}:
        command += ["--config", str(Path(args.config).resolve())]
    return dict(Label="local.quant-trader." + suffix, ProgramArguments=command,
                WorkingDirectory=str(ROOT), EnvironmentVariables=env, RunAtLoad=True,
                KeepAlive={"SuccessfulExit": False} if name == "basis" else True,
                ThrottleInterval=60 if name == "basis" else 30,
                ExitTimeOut=90 if name in {"basis", "cross"} else 20,
                StandardOutPath=str(PATHS.logs / (log + ".stdout.log")),
                StandardErrorPath=str(PATHS.logs / (log + ".stderr.log")))


def validate(name, args):
    if name == "ipo2":
        from quant_trader.notifications.ipo_watch2 import load_settings
        from quant_trader.notifications.config import load_settings as load_channel
        if not load_settings(args.config).enabled or load_channel(args.config) is None:
            raise ValueError("请启用 ipo.toml 的 IPO二和 setting.toml 的 notifications，并配置 api.toml 的 pushover")
    if name == "mac-notes":
        from quant_trader.notifications.mac_notes import load_settings
        from quant_trader.notifications.config import load_settings as load_channel
        if not load_settings(args.config).enabled or load_channel(args.config) is None:
            raise ValueError("请启用 daily-digest.toml 的 mac_notes 和 setting.toml 的 notifications，并配置 api.toml 的 pushover")
    if name == "daily":
        from quant_trader.notifications.digest_config import load_digest
        settings = load_digest(args.config)
        if not settings.enabled or not settings.has_content:
            raise ValueError("请在 daily-digest.toml 启用并填写名单")
    if name == "ipo":
        from quant_trader.strategies.ipo_config import load_ipo
        from quant_trader.notifications.config import load_settings
        if not load_ipo(args.config).enabled or load_settings(args.config) is None:
            raise ValueError("请在 ipo.toml 启用 IPO一/notifications，并在 api.toml 配置 pushover")


def status(name):
    if name == "ipo2":
        from quant_trader.notifications.ipo_watch2 import run
        run(type("Status", (), {"action": "status"})())
    if name == "mac-notes":
        from quant_trader.notifications.mac_notes import status as notes_status
        notes_status()
    if name in {"basis", "cross"}:
        path = PATHS.service(SERVICES[name][1], "main") / "status.json"
        if path.exists():
            state = json.loads(path.read_text())
            state.pop("uid", None)
            if name == "basis":
                for key in ("until", "heartbeat", "last_success"):
                    if key in state:
                        state[key] = datetime.fromtimestamp(state[key]).astimezone().isoformat(timespec="seconds")
            print(json.dumps(state, indent=2, ensure_ascii=False))
    if name == "ipo":
        from quant_trader.notifications.ipo_watch import status as ipo_status
        ipo_status()
    if name == "basis":
        conn = HTTPConnection("127.0.0.1", 18765, timeout=2)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            ok = response.status == 200 and "BTC 期现套利".encode() in response.read(65536)
            print("期现看板：", "可访问" if ok else f"页面异常 (HTTP {response.status})")
        except (OSError, HTTPException) as exc:
            print(f"期现看板：无法访问 ({exc})")
        finally:
            conn.close()


def manage(name, action, args):
    suffix, directory, _, _ = SERVICES[name]
    label = "local.quant-trader." + suffix
    domain = f"gui/{os.getuid()}"
    job = domain + "/" + label
    installed = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    current = launch("print", job)
    if action not in {"plan", "install"} and current.returncode not in (0, 113):
        checked(current)  # Never stop a process when the domain is inaccessible.
    if action == "status":
        print(name, next((line.strip() for line in current.stdout.splitlines() if "state =" in line), "未加载"))
        status(name)
        return
    if action == "resume":
        if name != "basis":
            raise ValueError("仅期现支持 resume")
        old = json.loads((PATHS.basis_watch / "status.json").read_text())
        if old.get("mode") != "paused" or not old.get("pause") or old["until"] <= time.time():
            raise ValueError("仅支持恢复本轮仍在有效期内的已暂停策略")
        (PATHS.basis_watch / "resume.json").write_text(json.dumps({k: old[k] for k in ("uid", "trade", "until", "pause")}))
        checked(launch("kickstart", "-k", job))
        return
    if action == "stop":
        if current.returncode == 0:
            checked(launch("bootout", job))
        installed.unlink(missing_ok=True)
        return
    if action == "start" and current.returncode == 0:
        print(name, "已加载；更新代码请使用 restart")
        return
    # Reuse the original deadline and contract on restart, never create a new run.
    # Information services must rebuild their spec so a moved config path cannot
    # persist in an installed LaunchAgent plist.
    spec = (plistlib.loads(installed.read_bytes())
            if action == "restart" and name not in {"ipo", "ipo2"}
            else specification(name, args))
    if action == "start":
        validate(name, args)
    folder = PATHS.service(directory, "main")
    folder.mkdir(parents=True, exist_ok=True)
    PATHS.logs.mkdir(parents=True, exist_ok=True)
    preview = folder / installed.name
    preview.write_bytes(plistlib.dumps(spec))
    if action == "plan":
        print(preview)
        return
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_bytes(preview.read_bytes())
    if action == "install":
        print(name, "登录启动配置已写入")
        return
    if current.returncode == 0:
        checked(launch("bootout", job))
    for attempt in range(20):
        result = launch("bootstrap", domain, str(installed))
        if result.returncode != 141 or attempt == 19:
            checked(result)
            break
        time.sleep(0.5)
    print(name, "已加载")


def main(service):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "install", "start", "restart", "status", "stop", "resume"))
    parser.add_argument("--config", default=(DIGEST_CONFIG if service in {"daily", "mac-notes"}
                                               else IPO_CONFIG if service in {"ipo", "ipo2"} else DEFAULT_CONFIG))
    parser.add_argument("--days", type=float, default=7)
    parser.add_argument("--contract", default="BTC-USD_UM-261225")
    if service == "dashboards":
        parser.add_argument("services", nargs="*", choices=("cross", "daily"))
    args = parser.parse_args()
    names = ([name + "-dashboard" for name in (args.services or ["cross", "daily"])]
             if service == "dashboards" else [service])
    if service == "cross":
        names.append("cross-dashboard")
    for name in names:
        manage(name, args.action, args)
