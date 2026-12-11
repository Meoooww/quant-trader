import fcntl
from dataclasses import replace
import sys
import threading
import time

from quant_trader.monitoring.runtime_log import get_logger
from .models import DeliveryError


class WorkerAlreadyRunning(RuntimeError):
    pass


class NotificationService:
    def __init__(self, store, channels, max_attempts=5, *, retention=None):
        self.store = store
        self.channels = channels
        self.max_attempts = max_attempts
        self.retention = dict(retention or {})
        self.logger = get_logger()
        self.stop_event = threading.Event()
        self.threads = []
        self.lock_file = None

    def report(self, code):
        self.logger.error("NOTIFICATION_DEGRADED %s", code)
        print(f"通知异常：{code}；检查通知账本和日志", file=sys.stderr)

    def publish(self, notification, *, related=()):
        try:
            created = (self.store.enqueue(notification, self.channels, related=related) if related
                       else self.store.enqueue(notification, self.channels))
        except Exception as exc:
            self.report(f"storage_{type(exc).__name__}")
            return False
        if created:
            for item in (notification, *related):
                self.logger.info("NOTIFICATION_QUEUED #%s %s %s", item.short_id, item.title, item.body)
        return created

    def start(self):
        if self.lock_file is not None:
            return
        lock_file = self.store.path.with_suffix(".lock").open("a")
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_file.close()
            raise WorkerAlreadyRunning("Another notification worker owns this database") from None
        except OSError:
            lock_file.close()
            raise
        self.lock_file = lock_file
        self.stop_event.clear()
        try:
            self.store.cleanup(time.time() - 14 * 86400)
            for channel in self.channels:
                thread = threading.Thread(target=self._run, args=(channel,), daemon=True,
                                          name=f"notify-{channel}")
                self.threads.append(thread)
                thread.start()
        except Exception:
            self.close()
            raise

    def process_once(self, channel, now=None):
        fixed_clock = now is not None
        now = time.time() if now is None else now
        task = self.store.claim(channel, now, self.max_attempts)
        if task is None:
            return False
        notification, attempts = task
        self.logger.info("NOTIFICATION_ATTEMPT #%s channel=%s attempt=%s",
                         notification.short_id, channel, attempts)
        try:
            outbound = replace(notification, retention_seconds=self.retention.get(notification.category))
            receipt = self.channels[channel].send(outbound)
        except DeliveryError as exc:
            delay = min(5 * 2 ** (attempts - 1), 60)
            finished_at = now if fixed_clock else time.time()
            status = "pending" if exc.retryable and attempts < self.max_attempts else "failed"
            self.store.finish(notification.event_id, channel, status, finished_at,
                              error=exc.code, delay=delay)
            self.logger.warning("NOTIFICATION_%s #%s channel=%s error=%s", status.upper(),
                                notification.short_id, channel, exc.code)
            if status == "failed":
                self.report(f"{channel}_{exc.code}")
        except Exception as exc:
            self.store.finish(notification.event_id, channel, "failed", now if fixed_clock else time.time(),
                              error=type(exc).__name__)
            self.report(f"{channel}_{type(exc).__name__}")
        else:
            self.store.finish(notification.event_id, channel, "accepted", now if fixed_clock else time.time(), receipt=receipt)
            self.logger.info("NOTIFICATION_ACCEPTED #%s channel=%s receipt=%s",
                             notification.short_id, channel, receipt)
        return True

    def _run(self, channel):
        last_cleanup = time.monotonic()
        try:
            while not self.stop_event.is_set():
                try:
                    worked = self.process_once(channel)
                    if time.monotonic() - last_cleanup > 3600:
                        self.store.cleanup(time.time() - 14 * 86400)
                        last_cleanup = time.monotonic()
                except Exception as exc:
                    self.report(f"{channel}_worker_{type(exc).__name__}")
                    self.stop_event.wait(5)
                    continue
                self.stop_event.wait(0.05 if worked else 0.5)
        finally:
            self.channels[channel].close()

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
