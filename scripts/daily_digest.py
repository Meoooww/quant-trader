"""Manage the independent macOS daily digest LaunchAgent."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.runtime_paths import PATHS, ROOT
from quant_trader.notifications.digest_config import load_digest

LABEL = "local.quant-trader.daily-digest"
DOMAIN = f"gui/{os.getuid()}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "start", "status", "stop"))
    action = parser.parse_args().action
    job = DOMAIN + "/" + LABEL
    installed = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    current = subprocess.run(["launchctl", "print", job], capture_output=True, text=True)
    if action == "status":
        print(next((line.strip() for line in current.stdout.splitlines() if "state =" in line), "未加载"))
        return
    if action == "stop":
        if current.returncode == 0:
            subprocess.run(["launchctl", "bootout", job], check=True)
        installed.unlink(missing_ok=True)
        return
    if action == "start":
        config = load_digest()
        if not config.enabled or not config.has_content:
            parser.error("请先在 configs/local/daily-digest.toml 启用并填写名单")
        if current.returncode == 0:
            print("每日通知服务已加载；名单及时间会自动重读。")
            return
    directory = PATHS.service("daily-digest", "main")
    directory.mkdir(parents=True, exist_ok=True)
    PATHS.logs.mkdir(parents=True, exist_ok=True)
    spec = dict(Label=LABEL, WorkingDirectory=str(ROOT), RunAtLoad=True, KeepAlive=True,
                ProgramArguments=[sys.executable, "-m", "quant_trader", "daily-digest", "watch"],
                EnvironmentVariables={"PYTHONPATH": str(ROOT / "src"), "PYTHONUNBUFFERED": "1"},
                ThrottleInterval=30,
                StandardOutPath=str(PATHS.logs / "daily-digest.stdout.log"),
                StandardErrorPath=str(PATHS.logs / "daily-digest.stderr.log"))
    preview = directory / (LABEL + ".plist")
    preview.write_bytes(plistlib.dumps(spec))
    if action == "plan":
        print(preview)
        return
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_bytes(preview.read_bytes())
    subprocess.run(["launchctl", "bootstrap", DOMAIN, str(installed)], check=True)
    print("每日通知服务已加载。")


if __name__ == "__main__":
    main()
