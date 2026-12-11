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
from vnpy.trader.constant import Direction, Exchange, OrderType
from vnpy.trader.object import OrderRequest
from quant_trader.notifications.models import EVENT_SUBMIT_FAILED
from vnpy_ctastrategy import APP_NAME
from futu import OrderType as FutuOrderType, TrdSide
from futu import TrdEnv
from quant_trader.strategies.nvda_test import NAME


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

    def test_blocked_submission_emits_failure_without_sending(self):
        request = OrderRequest(symbol="NVDA", exchange=Exchange.SMART, direction=Direction.LONG,
                               type=OrderType.LIMIT, volume=2, price=150, reference="test")
        self.gateway.write_log = Mock()
        self.assertEqual(self.gateway.send_order(request), "")
        events = [call.args[0] for call in self.gateway.event_engine.put.call_args_list]
        failures = [event for event in events if event.type == EVENT_SUBMIT_FAILED]
        self.assertEqual(len(failures), 1)
        self.assertIn("未提交券商", failures[0].data["reason"])

    def test_empty_order_id_emits_failure_and_preserves_return(self):
        self.gateway.env = TrdEnv.SIMULATE
        request = OrderRequest(symbol="NVDA", exchange=Exchange.SMART, direction=Direction.LONG,
                               type=OrderType.MARKET, volume=1, price=150, reference=f"{APP_NAME}_{NAME}")
        self.gateway.trade_ctx = Mock()
        self.gateway.trade_ctx.place_order.return_value = (0, pd.DataFrame())
        self.assertEqual(self.gateway.send_order(request), "")
        events = [call.args[0] for call in self.gateway.event_engine.put.call_args_list]
        self.assertEqual(sum(event.type == EVENT_SUBMIT_FAILED for event in events), 1)

    def test_submission_exception_remains_uncertain_and_is_reraised(self):
        self.gateway.env = TrdEnv.SIMULATE
        request = OrderRequest(symbol="NVDA", exchange=Exchange.SMART, direction=Direction.LONG,
                               type=OrderType.MARKET, volume=1, price=150, reference=f"{APP_NAME}_{NAME}")
        self.gateway.trade_ctx = Mock()
        self.gateway.trade_ctx.place_order.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.gateway.send_order(request)
        events = [call.args[0] for call in self.gateway.event_engine.put.call_args_list]
        failure = next(event for event in events if event.type == EVENT_SUBMIT_FAILED)
        self.assertIn("结果不确定", failure.data["reason"])

    def test_market_order_type_at_broker_boundary(self):
        self.gateway.trade_ctx = Mock()
        self.gateway.trade_ctx.place_order.return_value = (0, pd.DataFrame([{"order_id": "42"}]))
        for direction, side in [(Direction.LONG, TrdSide.BUY), (Direction.SHORT, TrdSide.SELL)]:
            req = OrderRequest(symbol="NVDA", exchange=Exchange.SMART, direction=direction,
                               type=OrderType.MARKET, volume=1, reference=f"{APP_NAME}_{NAME}")
            self.assertEqual(self.gateway.send_order(req), "FUTU_PAPER.42")
            self.gateway.trade_ctx.place_order.assert_called_with(
                price=0, qty=1, code="US.NVDA", trd_side=side, order_type=FutuOrderType.MARKET,
                trd_env=TrdEnv.SIMULATE)
