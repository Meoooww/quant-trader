"""Shared lifecycle for scheduled information jobs; delivery stays in the outbox."""
from contextlib import ExitStack, suppress
from datetime import datetime, timezone
import signal
import time
from threading import Event
from quant_trader.monitoring.runtime_log import setup
from quant_trader.runtime_paths import PATHS
from quant_trader.storage import locked, write_json
from .config import build_service
from .service import WorkerAlreadyRunning
from . import digest_delivery


def try_start_sender(service):
    # A manual send can share the watcher's queue and take over if it exits.
    with suppress(WorkerAlreadyRunning):
        service.start()


def wait_delivery(service, notice, seconds):
    deadline = time.monotonic() + seconds
    while True:
        if service.lock_file is None:
            try_start_sender(service)
        rows = digest_delivery.rows(service.store, notice.event_id)
        if not rows:
            print("消息已记录；该类别没有启用的推送目标。")
            return 0
        states = {row["status"] for row in rows}
        if (states and "pending" not in states) or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    for row in rows:
        print(f"{row['channel']} {row['status']} error={row['error'] or '-'}")
    if states == {"accepted"}:
        print("推送服务已接受，设备提醒需另行核对。")
        return 0
    if "pending" in states:
        print("消息仍在队列中，尚未确认发送成功；后台运行时会继续按重试策略处理。")
    else:
        print("发送未成功，请查看上面的投递状态及错误。")
    return 1


def run_job(name, args, load, perform, interval):
    """perform(settings, service, args) returns an exit code or (state, notice)."""
    log, stop, service, settings = setup(), Event(), None, None
    watch, scheduled = args.action == "watch", args.action in {"watch", "once"}
    folder = PATHS.service(name, "main")
    folder.mkdir(parents=True, exist_ok=True)
    def heartbeat(state, **extra):
        if scheduled:
            write_json(folder / "status.json", dict(at=datetime.now(timezone.utc).isoformat(), state=state, **extra))
    with ExitStack() as resources:
        if scheduled:
            try:
                resources.enter_context(locked(folder / "watch.lock"))
            except BlockingIOError:
                log.error("%s already running", name)
                return 2
        if watch:
            for sig in (signal.SIGTERM, signal.SIGINT):
                old = signal.signal(sig, lambda *_: stop.set())
                resources.callback(signal.signal, sig, old)
        try:
            while not stop.is_set():
                try:
                    settings = load(args.config)
                    if args.action in {"preview", "ipo"}:
                        return perform(settings, None, args)
                    if args.action != "send" and (not settings.enabled or not getattr(settings, "has_content", True)):
                        state, notice = ("empty" if settings.enabled else "disabled"), None
                        if service:
                            service.close()
                            service = None
                    else:
                        if service is None:
                            service = build_service(PATHS.notices(name), args.config)
                            if args.action == "send":
                                try_start_sender(service)
                            else:
                                service.start()
                        state, notice = perform(settings, service, args)
                    heartbeat(state)
                    if not watch:
                        print(state)
                        if notice:
                            return wait_delivery(service, notice, args.wait)
                        return 0 if state == "not_due" else 2
                except Exception as exc:
                    message = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                    log.error("%s: %s", name, message)
                    heartbeat("error", error=message)
                    if service:
                        service.close()
                        service = None
                    if not watch: return 2
                stop.wait(getattr(settings, "poll_seconds", interval))
        except KeyboardInterrupt:
            return 0
        finally:
            if service: service.close()
            if watch: heartbeat("stopped")
        return 0
