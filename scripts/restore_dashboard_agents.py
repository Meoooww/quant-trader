"""Return temporarily manual basis/daily processes to their existing LaunchAgents.

Run in a normal logged-in Mac terminal. By default only prints the intended work.
The launchd domain is checked before stopping any process. Failed activation
restores the original command in the background instead of leaving it stopped.
"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from quant_trader.runtime_paths import PATHS


def command(pid):
    return subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout.strip()


def stop_process(pid, expected):
    actual = command(pid)
    if not actual:
        return
    if expected not in actual:
        raise RuntimeError("进程身份已变化，未发送停止信号")
    os.kill(pid, signal.SIGTERM)
    for _ in range(60):
        if expected not in command(pid):
            return
        time.sleep(0.5)
    raise RuntimeError("进程尚未正常退出，未强制终止或启动第二份")


def activate(domain, label, pid, expected):
    installed = Path.home()/"Library/LaunchAgents"/(label+".plist")
    spec = plistlib.loads(installed.read_bytes())
    job = domain+"/"+label
    status = subprocess.run(["launchctl", "print", job], capture_output=True, text=True)
    if status.returncode not in (0, 113):
        raise RuntimeError(status.stderr.strip())
    managed = re.search(r"^\s*pid = (\d+)\s*$", status.stdout, re.M)
    if managed and int(managed[1]) == pid:
        print(label, "已由 launchd 托管")
        return
    if pid:
        stop_process(pid, expected)
    args = (["launchctl", "kickstart", job] if status.returncode == 0 else
            ["launchctl", "bootstrap", domain, str(installed)])
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        with open(spec["StandardOutPath"], "ab") as out, open(spec["StandardErrorPath"], "ab") as err:
            subprocess.Popen(spec["ProgramArguments"], cwd=spec.get("WorkingDirectory"),
                env={**os.environ, **spec.get("EnvironmentVariables", {})},
                stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True)
        raise RuntimeError("托管失败，已按原配置恢复后台进程："+result.stderr.strip())
    print(label, "已交回 launchd；请核对页面及最新心跳")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        print("将期现监控及每日通知页面交回各自 LaunchAgent；保留账户、期限、账本和持仓。")
        print("确认执行：在普通 Mac 终端运行本命令并添加 --apply。")
        return
    domain = f"gui/{os.getuid()}"
    check = subprocess.run(["launchctl", "print", domain], capture_output=True, text=True)
    if check.returncode:
        raise RuntimeError("当前终端无法访问 launchd，未停止任何进程："+check.stderr.strip())
    state = json.loads((PATHS.basis_watch/"status.json").read_text())
    activate(domain, "local.quant-trader.okx-demo-watch", state["pid"], "quant_trader.execution.basis_watch")
    listening = subprocess.run(["lsof", "-tiTCP:18777", "-sTCP:LISTEN"], capture_output=True, text=True)
    pids = set(listening.stdout.split())
    if len(pids) > 1:
        raise RuntimeError("18777 存在多个监听进程，请先核对")
    activate(domain, "local.quant-trader.daily-dashboard", int(pids.pop()) if pids else None, "serve_daily_dashboard.py")


if __name__ == "__main__":
    main()
