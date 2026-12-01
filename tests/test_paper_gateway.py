import logging
import logging.handlers
from datetime import datetime, timedelta
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
import pandas as pd

from quant_trader.monitoring import runtime_log

# SDK logging defaults outside workspace; tests do not connect to OpenD.
with patch.object(logging.handlers, "TimedRotatingFileHandler", return_value=logging.NullHandler()):
    from quant_trader.gateways.futu.paper_gateway import NvdaPaperGateway, NY
from vnpy.event import Event
from vnpy.trader.event import EVENT_LOG


class GatewayTest(TestCase):
    def setUp(self):
        self.gateway = NvdaPaperGateway(Mock(), "FUTU_PAPER")
        self.gateway.on_tick = Mock()
        self.now = datetime.now(NY)
        self.row = dict(code="US.NVDA", data_date=self.now.strftime("%Y-%m-%d"),
                        data_time=self.now.strftime("%H:%M:%S.%f"),
                        last_price=150, open_price=149, high_price=151,
                        low_price=148, prev_close_price=149, volume=100)
        self.book = dict(code="US.NVDA", Bid=[(150, 1)], Ask=[(150.01, 1)],
                         svr_recv_time_bid="", svr_recv_time_ask="")

    def test_us_milliseconds_and_empty_book_timestamp(self):
        self.gateway.process_quote(pd.DataFrame([self.row]))
        self.assertEqual(self.gateway.quote_stamp.microsecond, self.now.microsecond)
        self.gateway.process_orderbook(self.book)
        events = [c.args[0] for c in self.gateway.event_engine.put.call_args_list]
        self.assertTrue(any(e.type == "nvdaPaperBook" for e in events))

    def test_stale_quote_cannot_authorize_book(self):
        self.gateway.process_quote(pd.DataFrame([self.row]))
        self.gateway.quote_stamp -= timedelta(seconds=60)
        self.gateway.process_orderbook(self.book)
        events = [c.args[0] for c in self.gateway.event_engine.put.call_args_list]
        self.assertFalse(any(e.type == "nvdaPaperBook" for e in events))

    def test_global_log(self):
        logger = logging.getLogger("quant-trader")
        for h in logger.handlers[:]:
            h.close()
            logger.removeHandler(h)
        with tempfile.TemporaryDirectory() as directory, patch.object(runtime_log, "LOG_DIR", Path(directory)):
            runtime_log.setup()
            engine = Mock()
            runtime_log.attach(engine)
            handler = next(c.args[1] for c in engine.register.call_args_list if c.args[0] == EVENT_LOG)
            handler(Event(EVENT_LOG, Mock(gateway_name="FUTU_PAPER", msg="test message")))
            self.assertIn("test message", (Path(directory)/"runtime.log").read_text())
            for h in logger.handlers[:]:
                h.close()
                logger.removeHandler(h)
