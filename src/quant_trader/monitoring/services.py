"""Shared macOS service lifecycle; restart preserves installed run parameters."""
import argparse
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import plistlib
import signal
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


def _service_processes():
    """Find only processes whose argv contains a registered service command."""
    result = subprocess.run(["ps", "-axo", "pid=,command="],
                            capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "无法读取服务进程列表")
    markers = {
        name: tuple(command)
        for name, (_, _, _, command) in SERVICES.items()
    }
    matches = []
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 1)
        if len(fields) != 2:
            continue
        try:
            pid = int(fields[0])
        except ValueError:
            continue
        actual = fields[1].split()
        for name, expected in markers.items():
            # Worker argv starts after the Python executable; dashboards start
            # with their script path. Match the registered tokens in order.
            cursor = 0
            try:
                for token in expected:
                    cursor = actual.index(token, cursor) + 1
            except ValueError:
                continue
            matches.append((pid, name))
            break
    return matches


def _direct_record(name):
    return PATHS.service(SERVICES[name][1], "main") / "direct.json"


def _running_pids(name):
    return {pid for pid, service in _service_processes() if service == name}


def _start_direct(name, spec):
    running = _running_pids(name)
    if running:
        print(name, "已有运行进程：", ", ".join(map(str, sorted(running))))
        return
    PATHS.logs.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(spec["EnvironmentVariables"])
    with open(spec["StandardOutPath"], "ab", buffering=0) as stdout, \
            open(spec["StandardErrorPath"], "ab", buffering=0) as stderr:
        process = subprocess.Popen(
            spec["ProgramArguments"], cwd=spec["WorkingDirectory"], env=env,
            stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
            start_new_session=True, close_fds=True,
        )
    write = {"pid": process.pid, "started": time.time(), "backend": "direct", "spec": spec}
    _direct_record(name).write_text(json.dumps(write, indent=2))
    print(name, f"已启动（独立进程，PID {process.pid}；launchd 未托管）")


def _stop_direct(name):
    record = _direct_record(name)
    if not record.exists():
        return
    try:
        data = json.loads(record.read_text())
        pid = int(data["pid"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"无法读取 {record}: {exc}") from exc
    running = _running_pids(name)
    if pid not in running:
        if pid in {active for active, _ in _service_processes()}:
            raise RuntimeError(f"PID {pid} 正在运行，但命令与 {name} 服务不匹配，未停止")
        record.unlink(missing_ok=True)
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if pid not in _running_pids(name):
            record.unlink(missing_ok=True)
            print(name, f"独立进程已停止（PID {pid}）")
            return
        time.sleep(0.2)
    raise RuntimeError(f"{name} 独立进程 PID {pid} 收到停止信号后仍在运行")


def stop_all():
    """Unload every quant-trader LaunchAgent and stop matching workers."""
    domain = f"gui/{os.getuid()}"
    failures = []
    deferred_bootout = []
    stopped = []
    for name, (suffix, _, _, _) in SERVICES.items():
        label = "local.quant-trader." + suffix
        job = domain + "/" + label
        installed = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        result = launch("bootout", job)
        # 3 and 113 both mean the target job is already absent. 141 can occur
        # when this login session refuses a launchctl mutation. Defer it until
        # the worker process check below, which catches a KeepAlive restart.
        if result.returncode not in (0, 3, 113):
            if result.returncode == 141:
                deferred_bootout.append((label, result.stderr.strip() or "launchctl bootout failed"))
            else:
                failures.append(f"{label}: {result.stderr.strip() or 'launchctl bootout failed'}")
        else:
            installed.unlink(missing_ok=True)
            stopped.append(label)

    remaining = []
    process_check_ok = True
    try:
        for pid, name in _service_processes():
            label = "local.quant-trader." + SERVICES[name][0]
            try:
                os.kill(pid, signal.SIGTERM)
                stopped.append(f"{label} pid={pid}")
            except ProcessLookupError:
                pass
            except OSError as exc:
                failures.append(f"{label} pid={pid}: {exc}")
    except (OSError, RuntimeError) as exc:
        failures.append("进程扫描: " + str(exc))
        process_check_ok = False

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            remaining = _service_processes()
        except (OSError, RuntimeError) as exc:
            failures.append("停止核验: " + str(exc))
            process_check_ok = False
            break
        if not remaining:
            break
        time.sleep(0.2)
    else:
        failures.extend(
            f"{SERVICES[name][0]} pid={pid} 仍在运行"
            for pid, name in remaining
        )

    if deferred_bootout:
        if process_check_ok and not remaining:
            for label, _ in deferred_bootout:
                installed = Path.home() / "Library/LaunchAgents" / (label + ".plist")
                installed.unlink(missing_ok=True)
                stopped.append(label)
        else:
            failures.extend(f"{label}: {error}" for label, error in deferred_bootout)

    if failures:
        print("未能确认全部服务已停止：")
        for failure in failures:
            print("-", failure)
        return 1
    print("已停止 quant-trader 服务：" + (", ".join(stopped) if stopped else "无已加载服务"))
    return 0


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
    if action not in {"plan", "install"} and current.returncode not in (0, 113) and not (
            current.returncode == 141 and action in {"start", "stop", "status"}):
        checked(current)  # Never stop a process when the domain is inaccessible.
    if action == "status":
        if current.returncode == 141:
            print(name, "launchd 状态不可查询（141: Reentrancy avoided）")
        else:
            print(name, next((line.strip() for line in current.stdout.splitlines() if "state =" in line), "未加载"))
        try:
            direct = json.loads(_direct_record(name).read_text())
            if int(direct["pid"]) in _running_pids(name):
                print(name, f"独立进程运行中（PID {direct['pid']}；launchd 未托管）")
        except FileNotFoundError:
            pass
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
        _stop_direct(name)
        installed.unlink(missing_ok=True)
        if current.returncode != 0:
            print(name, "已停止；launchd 未托管此服务")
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
        if _running_pids(name):
            direct = _direct_record(name)
            if direct.exists():
                print(name, "独立进程已运行")
            else:
                print(name, "服务进程已运行")
            return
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
    if action == "start" and current.returncode == 141:
        _start_direct(name, spec)
        return
    if current.returncode == 0:
        checked(launch("bootout", job))
    for attempt in range(20):
        result = launch("bootstrap", domain, str(installed))
        if result.returncode != 141 or attempt == 19:
            break
        time.sleep(0.5)
    if result.returncode:
        if action == "start" and result.returncode in (5, 141):
            _start_direct(name, spec)
            return
        checked(result)
    print(name, "已加载")


def main(service):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "install", "start", "restart", "status", "stop", "resume", "stop-all"))
    parser.add_argument("--config", default=(DIGEST_CONFIG if service in {"daily", "mac-notes"}
                                               else IPO_CONFIG if service in {"ipo", "ipo2"} else DEFAULT_CONFIG))
    parser.add_argument("--days", type=float, default=7)
    parser.add_argument("--contract", default="BTC-USD_UM-261225")
    if service == "dashboards":
        parser.add_argument("services", nargs="*", choices=("cross", "daily"))
    args = parser.parse_args()
    if args.action == "stop-all":
        raise SystemExit(stop_all())
    names = ([name + "-dashboard" for name in (args.services or ["cross", "daily"])]
             if service == "dashboards" else [service])
    if service == "cross":
        names.append("cross-dashboard")
    for name in names:
        manage(name, args.action, args)
