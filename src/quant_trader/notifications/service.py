from quant_trader.storage import acquire_lock
from dataclasses import replace
import sys, threading, time

from quant_trader.monitoring.runtime_log import get_logger
from .models import DeliveryError


class WorkerAlreadyRunning(RuntimeError):
    pass


class NotificationService:
    def __init__(self, store, channels, max_attempts=5, *, retention=None, routes=None):
        self.store, self.channels, self.max_attempts = store, channels, max_attempts
        self.retention = dict(retention or {})
        self.routes = routes if routes is not None else {"default": tuple(channels)}
        self.logger = get_logger()
        self.stop_event = threading.Event()
        self.threads, self.lock_file = [], None

    def report(self, code):
        self.logger.error("NOTIFICATION_DEGRADED %s", code)
        print(f"通知异常：{code}；检查通知账本和日志", file=sys.stderr)

    def publish(self, notification, *, related=()):
        try:
            channels = self.routes.get(notification.category, self.routes["default"])
            created = self.store.enqueue(notification, channels, related=related)
        except Exception as exc:
            self.report(f"storage_{type(exc).__name__}")
            return False
        if created:
            for item in (notification, *related):
                self.logger.info("NOTIFICATION_QUEUED #%s %s %s", item.short_id, item.title, item.body)
        return created

    def start(self):
        if self.lock_file is not None: return
        try:
            self.lock_file = acquire_lock(self.store.path.with_suffix(".lock"))
        except BlockingIOError:
            raise WorkerAlreadyRunning("Another notification worker owns this database") from None
        self.stop_event.clear()
        try:
            self._cleanup()
            for channel in self.channels:
                thread = threading.Thread(target=self._run, args=(channel,), daemon=True, name=f"notify-{channel}")
                self.threads.append(thread)
                thread.start()
        except Exception:
            self.close()
            raise

    def process_once(self, channel, now=None):
        task = self.store.claim(channel, time.time() if now is None else now, self.max_attempts)
        if task is None: return False
        notice, attempts = task
        self.logger.info("NOTIFICATION_ATTEMPT #%s channel=%s attempt=%s", notice.short_id, channel, attempts)
        try:
            ttl = notice.retention_seconds if notice.retention_seconds is not None else self.retention.get(notice.category)
            receipt = self.channels[channel].send(replace(notice, retention_seconds=ttl or None))
        except Exception as exc:
            known = isinstance(exc, DeliveryError)
            code = exc.code if known else type(exc).__name__
            retry = known and exc.retryable and attempts < self.max_attempts
            status = "pending" if retry else "failed"
            self.store.finish(notice.event_id, channel, status, time.time() if now is None else now,
                              error=code, delay=min(5 * 2 ** (attempts - 1), 60) if known else 0)
            self.logger.warning("NOTIFICATION_%s #%s channel=%s error=%s", status.upper(), notice.short_id, channel, code)
            if not retry:
                self.report(f"{channel}_{code}")
        else:
            self.store.finish(notice.event_id, channel, "accepted", time.time() if now is None else now, receipt=receipt)
            self.logger.info("NOTIFICATION_ACCEPTED #%s channel=%s receipt=%s", notice.short_id, channel, receipt)
        return True

    def _run(self, channel):
        last_cleanup = time.monotonic()
        try:
            while not self.stop_event.is_set():
                try:
                    worked = self.process_once(channel)
                    if time.monotonic() - last_cleanup > 3600:
                        self._cleanup()
                        last_cleanup = time.monotonic()
                except Exception as exc:
                    self.report(f"{channel}_worker_{type(exc).__name__}")
                    self.stop_event.wait(5)
                    continue
                self.stop_event.wait(0.05 if worked else 0.5)
        finally:
            self.channels[channel].close()

    def _cleanup(self):
        now = time.time()
        self.store.expire(now)
        self.store.cleanup(now - 14 * 86400)

    def close(self):
        self.stop_event.set()
        deadline = time.monotonic() + 6
        for thread in self.threads:
            thread.join(max(0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in self.threads):
            self.report("worker_shutdown_timeout")
            return
        self.threads.clear()
        for channel in self.channels.values():
            channel.close()
        if self.lock_file is not None:
            self.lock_file.close()
            self.lock_file = None
