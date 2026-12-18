"""One application log across UI, gateway, CTA and uncaught exceptions."""
import logging, signal, sys, threading
from logging.handlers import TimedRotatingFileHandler
from quant_trader.runtime_paths import PATHS

LOG_DIR = PATHS.logs


def get_logger(): return logging.getLogger("quant-trader")


def setup():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = get_logger()
    if not logger.handlers:
        handler = TimedRotatingFileHandler(LOG_DIR / "runtime.log", when="midnight", backupCount=14, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        sys.excepthook = lambda t, v, tb: logger.error("uncaught", exc_info=(t, v, tb))
        threading.excepthook = lambda a: logger.error(
            "thread %s", a.thread.name, exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    return logger


def stop_event():
    """For standalone watchers whose signal handlers live until process exit."""
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return stop
