import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from unittest.mock import Mock, patch

from vnpy.event import Event
from vnpy.trader.constant import Status
from quant_trader.strategies import nvda_opening_range as orb


class OpeningRangeTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 30, 9, 50, tzinfo=orb.NY)
        self.clock = patch.object(orb, "datetime", wraps=datetime).start()
        self.addCleanup(patch.stopall)
        self.clock.now.side_effect = lambda tz: self.now
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "state.json"
        patch.object(orb, "get_file_path", return_value=path).start()
        self.engine = Mock()
        self.engine.main_engine.get_contract.return_value.gateway_name = orb.GATEWAY
        self.s = orb.NvdaOpeningRangeStrategy(self.engine, orb.NAME, "NVDA.SMART", {})
        self.s.trading = True
        self.s.on_start()
        self.s.gw.clear_to_send.return_value = True
        self.s.buy = Mock(return_value=["FUTU_PAPER.1"])
        self.s.sell = Mock(return_value=["FUTU_PAPER.2"])
        self.rows = []
        for i in range(21):
            stamp = self.now.replace(minute=30) + timedelta(minutes=i)
            self.rows.append(dict(time_key=stamp.strftime("%Y-%m-%d %H:%M:%S"),
                                  low=149, high=150 if i<15 else 150.5,
                                  close=150.15 if i==19 else 149.99))
        self.s.gw.minutes.return_value = self.rows
        self.book(150.11)

    def book(self, bid):
        self.s.on_book(Event(orb.BOOK, (bid, bid+0.01, monotonic())))

    def fill_buy(self):
        self.s.step(self.now)
        self.s.buy.assert_called_once()
        self.s.settle(Status.ALLTRADED, 1)
        self.s.next_submit = 0

    def test_stop_and_duplicate(self):
        self.fill_buy()
        self.book(149)
        self.book(148.8)
        self.s.sell.assert_called_once()
        self.s.settle(Status.ALLTRADED, 1)
        self.s.step(self.now)
        self.s.on_stop()
        self.s.on_start()
        self.s.step(self.now)
        self.assertEqual(self.s.stage, "done")

    def test_take_profit(self):
        self.fill_buy()
        self.book(151)
        self.assertEqual(self.s.reason, "区间止盈")

    def test_close_stop(self):
        self.fill_buy()
        for i in range(21,26):
            stamp = self.now.replace(minute=30) + timedelta(minutes=i)
            self.rows.append(dict(time_key=stamp.isoformat(), low=149, high=150, close=150))
        self.now += timedelta(minutes=5)
        self.s.last_bars = 0
        self.s.step(self.now)
        self.assertEqual(self.s.reason, "五分钟收盘止损")

    def test_clock_exit(self):
        self.fill_buy()
        self.now = self.now.replace(hour=15, minute=45)
        self.s.step(self.now)
        self.s.sell.assert_called_once()

    def test_incomplete_or_false_breakout(self):
        self.assertIsNone(orb.levels_and_close(self.rows[1:], self.now))
        self.assertIsNone(orb.levels_and_close(self.rows[:-1], self.now))
        self.rows[19]["close"] = 150
        self.s.step(self.now)
        self.s.buy.assert_not_called()

    def test_cancel_cutoff(self):
        self.s.step(self.now)
        self.s.gw.order_state.return_value = (Status.NOTTRADED, 0)
        self.now = self.now.replace(hour=11, minute=0)
        self.s.step(self.now)
        self.s.gw.cancel_by_id.assert_called_once_with("FUTU_PAPER.1")
        self.s.settle(Status.CANCELLED, 0)
        self.assertEqual(self.s.stage, "skip_day")

    def test_date_window(self):
        for offset, allowed in [(-1,False),(0,True),(1,True),(2,False)]:
            self.assertEqual(orb.entry_window(self.now+timedelta(days=offset)), allowed)
        self.assertFalse(orb.entry_window(self.now.replace(hour=11, minute=0)))
