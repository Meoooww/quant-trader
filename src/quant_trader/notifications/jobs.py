"""Shared lifecycle for scheduled information jobs; delivery stays in the outbox."""
from contextlib import ExitStack
from datetime import datetime, timezone
import signal
from threading import Event
import time
from quant_trader.monitoring.runtime_log import setup
from quant_trader.runtime_paths import PATHS
from quant_trader.storage import locked, write_json
from .config import build_service
from .service import WorkerAlreadyRunning
from . import digest_delivery

def wait_delivery(service, notice, seconds):
    deadline = time.monotonic() + seconds
    while True:
        try:
            if service.lock_file is None:
                service.start()
        except WorkerAlreadyRunning:
            pass
        rows = digest_delivery.rows(service.store, notice.event_id)
        if (rows and all(r["status"] != "pending" for r in rows)) or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    for row in rows:
        print(f"{row['status']} error={row['error'] or '-'}")
    print("accepted 表示推送服务接受，设备提醒需另行核对。")
    return 0 if rows and all(r["status"] == "accepted" for r in rows) else 1

def run_job(name, args, load, perform, interval):
    """perform(settings, service, args) returns an exit code or (state, notice)."""
    log, stop, service, settings = setup(), Event(), None, None
    folder = PATHS.service(name, "main")
    folder.mkdir(parents=True, exist_ok=True)
    def heartbeat(state, **extra):
        if args.action in {"watch", "once"}:
            write_json(folder / "status.json", dict(at=datetime.now(timezone.utc).isoformat(), state=state, **extra))
    with ExitStack() as resources:
        if args.action in {"watch", "once"}:
            try:
                resources.enter_context(locked(folder / "watch.lock"))
            except BlockingIOError:
                log.error("%s already running", name)
                return 2
        if args.action == "watch":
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
                            try:
                                service.start()
                            except WorkerAlreadyRunning:
                                if args.action != "send":
                                    raise
                        state, notice = perform(settings, service, args)
                    heartbeat(state)
                    if args.action != "watch":
                        print(state)
                        return wait_delivery(service, notice, args.wait) if notice else (0 if state == "not_due" else 2)
                except Exception as exc:
                    message = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                    log.error("%s: %s", name, message)
                    heartbeat("error", error=message)
                    if service:
                        service.close()
                        service = None
                    if args.action != "watch":
                        return 2
                stop.wait(getattr(settings, "poll_seconds", interval))
        except KeyboardInterrupt:
            return 0
        finally:
            if service:
                service.close()
            if args.action == "watch":
                heartbeat("stopped")
        return 0
