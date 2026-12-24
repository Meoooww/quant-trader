"""Shared macOS service lifecycle; restart preserves installed run parameters."""
import argparse, json, os, plistlib, signal, subprocess, sys, time
from contextlib import suppress
from importlib import import_module
from datetime import datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from quant_trader.validation import reject_if
from quant_trader.runtime_paths import PATHS, ROOT
from quant_trader.storage import read_json, write_json
from quant_trader.settings import DEFAULT_CONFIG, DIGEST_CONFIG, IPO_CONFIG

# name: launchd label suffix, runtime directory, log prefix, Python arguments
SERVICES = {
    "basis": ("okx-demo-watch", "basis-watch", "okx-watch", ["-m", "quant_trader.execution.basis_watch"]),
    "cross": ("cross-spot-demo", "cross-watch", "cross-watch", ["-m", "quant_trader.execution.cross_watch"]),
    **{name: (job, job, job, ["-m", "quant_trader", job, "watch"]) for name, job in
       (("daily", "daily-digest"), ("ipo", "ipo-watch"), ("ipo2", "ipo-watch2"), ("mac-notes", "mac-notes"))},
    **{job: (job, job, job, [str(ROOT / f"scripts/serve_{job.replace('-', '_')}.py")])
       for job in ("cross-dashboard", "daily-dashboard")},
}
DOMAIN = f"gui/{os.getuid()}"


def agent(name):
    label = "local.quant-trader." + SERVICES[name][0]
    return DOMAIN + "/" + label, Path.home() / "Library/LaunchAgents" / (label + ".plist")


def launch(*args): return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def checked(result):
    if result.returncode: raise RuntimeError(result.stderr.strip() or "launchctl failed")


def _service_processes():
    """Find only processes whose argv contains a registered service command."""
    result = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True)
    if result.returncode: raise RuntimeError(result.stderr.strip() or "无法读取服务进程列表")
    matches = []
    for line in result.stdout.splitlines():
        pid, *argv = line.split() or [""]
        if not pid.isdigit(): continue
        # Only accept registered Python commands, never a shell containing similar tokens.
        if argv[:2] == ["/usr/bin/caffeinate", "-i"]:
            argv = argv[2:]
        if not argv or not Path(argv[0]).name.lower().startswith("python"): continue
        for name, (*_, command) in SERVICES.items():
            if argv[1:1 + len(command)] == command:
                matches.append((int(pid), name))
                break
    return matches


def _direct_record(name): return PATHS.service(SERVICES[name][1], "main") / "direct.json"


def _running_pids(name): return {pid for pid, service in _service_processes() if service == name}


def _start_direct(name, spec):
    if running := _running_pids(name):
        return print(name, "已有运行进程：", ", ".join(map(str, sorted(running))))
    PATHS.logs.mkdir(parents=True, exist_ok=True)
    with open(spec["StandardOutPath"], "ab") as stdout, open(spec["StandardErrorPath"], "ab") as stderr:
        process = subprocess.Popen(spec["ProgramArguments"], cwd=spec["WorkingDirectory"],
                                   env={**os.environ, **spec["EnvironmentVariables"]}, stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr, start_new_session=True)
    write_json(_direct_record(name), dict(pid=process.pid, started=time.time(), backend="direct", spec=spec))
    print(name, f"已启动（独立进程，PID {process.pid}；launchd 未托管）")


def _terminate(workers, timeout):
    # Signal only verified service PIDs, then check for survivors (including KeepAlive restarts).
    failures = []
    for pid, name in (_service_processes() if workers is None else workers):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError as exc:
            failures.append(f"{name} pid={pid}: {exc}")
    deadline = time.monotonic() + timeout
    while True:
        remaining = [(pid, name) for pid, name in _service_processes() if workers is None or (pid, name) in workers]
        if not remaining or time.monotonic() >= deadline:
            return failures + [f"{name} pid={pid} 仍在运行" for pid, name in remaining]
        time.sleep(0.2)


def _stop_direct(name):
    record = _direct_record(name)
    if not record.exists(): return
    pid = int(read_json(record)["pid"])
    running = dict(_service_processes())
    if pid in running:
        if running[pid] != name: raise RuntimeError(f"PID {pid} 与 {name} 服务不匹配，未停止")
        failures = _terminate([(pid, name)], 10)
        if failures: raise RuntimeError("；".join(failures))
        print(name, f"独立进程已停止（PID {pid}）")
    record.unlink(missing_ok=True)


def stop_all():
    failures = []
    for name in SERVICES:
        job, installed = agent(name)
        result = launch("bootout", job)
        # A missing worker cannot prove launchd unloaded a KeepAlive job.
        if result.returncode in (0, 3, 113):
            installed.unlink(missing_ok=True)
        else:
            failures.append(f"{job}: {result.stderr.strip() or 'launchctl bootout failed'}")
    try:
        failures.extend(_terminate(None, 5))
    except (OSError, RuntimeError) as exc:
        failures.append("进程停止核验: " + str(exc))
    if failures:
        print("未能确认全部服务已停止：", *failures, sep="\n- ")
        return 1
    print("已停止 quant-trader 服务：" + ", ".join(SERVICES))
    return 0


def specification(name, args):
    suffix, _, log, command = SERVICES[name]
    command = [sys.executable, *command]
    env = {"PYTHONPATH": str(ROOT / "src"), "PYTHONUNBUFFERED": "1"}
    if name in {"basis", "cross"}:
        command = ["/usr/bin/caffeinate", "-i", *command]
    if name == "basis":
        reject_if(not 0 < args.days <= 60, "--days 需大于零且不超过 60")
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


def info_module(name):
    return import_module("quant_trader.notifications." + SERVICES[name][1].replace("-", "_"))


def validate(name, args):
    from quant_trader.notifications.config import load_settings as channel
    if name not in {"daily", "ipo", "ipo2", "mac-notes"}:
        return
    settings = info_module(name).load_settings(args.config)
    if name == "daily":
        reject_if(not settings.enabled or not settings.has_content, "请在 daily-digest.toml 启用并填写名单")
    elif not settings.enabled or channel(args.config) is None:
        raise ValueError(f"请启用 {name} 和 setting.toml 的 notifications，并配置 api.toml 的 pushover")


def status(name):
    if name in {"ipo", "ipo2", "mac-notes"}: return info_module(name).run(argparse.Namespace(action="status"))
    if name in {"basis", "cross"}:
        path = _direct_record(name).with_name("status.json")
        if path.exists():
            state = read_json(path)
            state.pop("uid", None)
            if name == "basis":
                for key in {"until", "heartbeat", "last_success"} & state.keys():
                    state[key] = datetime.fromtimestamp(state[key]).astimezone().isoformat(timespec="seconds")
            print(json.dumps(state, indent=2, ensure_ascii=False))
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
    job, installed = agent(name)
    current = launch("print", job)
    if action not in {"plan", "install"} and current.returncode not in (0, 113) and not (
            current.returncode == 141 and action in {"start", "stop", "status"}):
        checked(current)  # Never stop a process when the domain is inaccessible.
    if action == "status":
        if current.returncode == 141:
            print(name, "launchd 状态不可查询（141: Reentrancy avoided）")
        else:
            print(name, next((line.strip() for line in current.stdout.splitlines() if "state =" in line), "未加载"))
        with suppress(FileNotFoundError):
            pid = int(read_json(_direct_record(name))["pid"])
            if pid in _running_pids(name):
                print(name, f"独立进程运行中（PID {pid}；launchd 未托管）")
        return status(name)
    if action == "resume":
        reject_if(name != "basis", "仅期现支持 resume")
        old = read_json(PATHS.basis_watch / "status.json")
        if old.get("mode") != "paused" or not old.get("pause") or old["until"] <= time.time():
            raise ValueError("仅支持恢复本轮仍在有效期内的已暂停策略")
        write_json(PATHS.basis_watch / "resume.json", {k: old[k] for k in ("uid", "trade", "until", "pause")})
        return checked(launch("kickstart", "-k", job))
    if action == "stop":
        if current.returncode == 0:
            checked(launch("bootout", job))
        _stop_direct(name)
        installed.unlink(missing_ok=True)
        if current.returncode != 0:
            print(name, "已停止；launchd 未托管此服务")
        return
    if action == "start" and current.returncode == 0:
        return print(name, "已加载；更新代码请使用 restart")
    # Reuse the original deadline and contract on restart, never create a new run.
    # Information services must rebuild their spec so a moved config path cannot
    # persist in an installed LaunchAgent plist.
    spec = (plistlib.loads(installed.read_bytes())
            if action == "restart" and name not in {"ipo", "ipo2"}
            else specification(name, args))
    if action == "start":
        validate(name, args)
        if _running_pids(name):
            return print(name, "独立进程已运行" if _direct_record(name).exists() else "服务进程已运行")
    folder = _direct_record(name).parent
    folder.mkdir(parents=True, exist_ok=True)
    PATHS.logs.mkdir(parents=True, exist_ok=True)
    preview = folder / installed.name
    preview.write_bytes(plistlib.dumps(spec))
    if action == "plan": return print(preview)
    installed.parent.mkdir(parents=True, exist_ok=True)
    installed.write_bytes(preview.read_bytes())
    if action == "install": return print(name, "登录启动配置已写入")
    if action == "start" and current.returncode == 141: return _start_direct(name, spec)
    if current.returncode == 0:
        checked(launch("bootout", job))
    for attempt in range(20):
        result = launch("bootstrap", DOMAIN, str(installed))
        if result.returncode != 141 or attempt == 19: break
        time.sleep(0.5)
    if action == "start" and result.returncode in (5, 141): return _start_direct(name, spec)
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
    if args.action == "stop-all": raise SystemExit(stop_all())
    names = ([name + "-dashboard" for name in (args.services or ["cross", "daily"])]
             if service == "dashboards" else [service])
    if service == "cross": names.append("cross-dashboard")
    for name in names:
        manage(name, args.action, args)
