"""Manage the independent macOS IPO evaluation LaunchAgent."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.runtime_paths import PATHS, ROOT
from quant_trader.strategies.ipo_config import DEFAULT_CONFIG, load_ipo

LABEL = "local.quant-trader.ipo-watch"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "start", "status", "stop"))
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    args = parser.parse_args()
    domain = f"gui/{os.getuid()}"
    job = domain + "/" + LABEL
    installed = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    current = subprocess.run(["launchctl", "print", job], capture_output=True, text=True)
    if args.action == "status":
        print(next((line.strip() for line in current.stdout.splitlines() if "state =" in line), "未加载"))
        from quant_trader.notifications.ipo_watch import status
        status()
        return
    if args.action == "stop":
        if current.returncode == 0:
            subprocess.run(["launchctl", "bootout", job], check=True)
        installed.unlink(missing_ok=True)
        print("IPO 盯盘已停止。")
        return
    settings = load_ipo(args.config)
    if args.action == "start":
        if not settings.enabled:
            parser.error("请先在 ipo-hk.toml 设置 [watch] enabled = true")
        from quant_trader.notifications.config import load_settings
        if load_settings() is None:
            parser.error("请先配置 notifications.toml 的 Pushover 通道")
        if current.returncode == 0:
            print("IPO 盯盘已加载；原配置文件自动重读。更换配置路径请先 stop 再 start。")
            return
    directory = PATHS.service("ipo-watch", "main")
    directory.mkdir(parents=True, exist_ok=True)
    PATHS.logs.mkdir(parents=True, exist_ok=True)
    spec = dict(Label=LABEL, WorkingDirectory=str(ROOT), RunAtLoad=True, KeepAlive=True,
                ProgramArguments=[sys.executable, "-m", "quant_trader", "ipo-watch", "watch",
                                  "--config", str(Path(args.config).resolve())],
                EnvironmentVariables={"PYTHONPATH": str(ROOT / "src"), "PYTHONUNBUFFERED": "1"},
                ThrottleInterval=30,
                StandardOutPath=str(PATHS.logs / "ipo-watch.stdout.log"),
                StandardErrorPath=str(PATHS.logs / "ipo-watch.stderr.log"))
    preview = directory / (LABEL + ".plist")
    preview.write_bytes(plistlib.dumps(spec))
    if args.action == "plan":
        print(preview)
        return
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_bytes(preview.read_bytes())
    subprocess.run(["launchctl", "bootstrap", domain, str(installed)], check=True)
    print("IPO 盯盘已加载；每日按配置时间生成并推送一次。")


if __name__ == "__main__":
    main()
