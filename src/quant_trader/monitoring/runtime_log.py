"""One application log across UI, gateway, CTA and uncaught exceptions."""
import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
import sys
import threading
import time

LOG_DIR = Path(__file__).resolve().parents[3] / "var" / "logs"


def get_logger():
    return logging.getLogger("quant-trader")


def setup():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = get_logger()
    if not logger.handlers:
        handler = TimedRotatingFileHandler(LOG_DIR / "runtime.log", when="midnight",
                                          backupCount=14, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        sys.excepthook = lambda t, v, tb: logger.error("uncaught", exc_info=(t, v, tb))
        threading.excepthook = lambda a: logger.error(
            "thread %s", a.thread.name, exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    return logger


def attach(engine):
    from vnpy.event import EVENT_TIMER
    from vnpy.trader.event import EVENT_LOG, EVENT_ORDER, EVENT_TRADE, EVENT_POSITION
    from vnpy_ctastrategy.base import EVENT_CTA_LOG
    logger = setup()
    logger.info("START process=%s", __import__("os").getpid())
    def record(event):
        data = event.data
        if event.type in (EVENT_LOG, EVENT_CTA_LOG):
            logger.info("%s %s", getattr(data, "gateway_name", ""), data.msg)
        else:
            fields = ("vt_symbol", "vt_orderid", "status", "direction", "price", "volume", "traded")
            logger.info("%s %s", event.type, {k: str(getattr(data, k)) for k in fields if hasattr(data, k)})
    for event in (EVENT_LOG, EVENT_CTA_LOG, EVENT_ORDER, EVENT_TRADE, EVENT_POSITION):
        engine.register(event, record)
    last = [time.time(), 0]
    def heartbeat(event):
        now = time.time()
        if now-last[0] > 10:
            logger.warning("EVENT_LOOP_GAP %.1fs (sleep, scheduling or blocking call; inspect OS logs)", now-last[0])
        last[0] = now
        if now-last[1] >= 60:
            logger.info("HEARTBEAT event_loop_alive")
            last[1] = now
    engine.register(EVENT_TIMER, heartbeat)
