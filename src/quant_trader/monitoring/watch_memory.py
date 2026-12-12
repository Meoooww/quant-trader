"""Record memory usage for the current watcher at scan boundaries."""
import logging
from logging.handlers import RotatingFileHandler
import os
import resource
import subprocess
import sys
import time

from quant_trader.runtime_paths import PATHS


class WatchMemory:
    def __init__(self, name):
        self.next_sample = 0.0
        self.logger = logging.Logger(f"{name}.memory", logging.INFO)
        handler = RotatingFileHandler(PATHS.logs / f"{name}.memory.log",
                                      maxBytes=1024 * 1024, backupCount=3,
                                      encoding="utf-8", delay=True)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self.logger.addHandler(handler)

    def record(self, event, state):
        now = time.monotonic()
        if event == "sample" and now < self.next_sample:
            return
        self.next_sample = now + 300
        pid = os.getpid()
        try:
            rss = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "rss="],
                                         timeout=1, stderr=subprocess.DEVNULL)
            current = f"{int(rss) / 1024:.1f}"
        except (OSError, ValueError, subprocess.SubprocessError):
            current = "unavailable"
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_mib = peak / (1024**2 if sys.platform == "darwin" else 1024)
        self.logger.info("event=%s pid=%d cycles=%s mode=%s rss_mib=%s peak_rss_mib=%.1f",
                         event, pid, state.get("cycles", 0), state.get("mode", "starting"),
                         current, peak_mib)
