import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import Mock

from quant_trader.execution.cross_spot import execute, replay_paper, settle


class CrossSpotTest(unittest.TestCase):
    def record(self):
        return dict(id="abc", asset="BTC", plan=dict(buy="okx",sell="binance",qty=D("1"),
                    buy_limit=D("10"),sell_limit=D("11"),rebalance=D("0")), state="attention",
                    before={"okx":{"USDT":10},"binance":{"BTC":1}}, orders={},attempted=[])

    def test_late_fills_do_not_delay_sell(self):
        venues = {"okx":Mock(), "binance":Mock()}
        buy = dict(terminal=True,qty=D("1"),fills=[("a",D(1),D(10),"BTC",D("0.001"))])
        venues["okx"].status.side_effect = [dict(buy,fills=[]),buy]
        venues["binance"].status.return_value = dict(terminal=True,qty=D("1"),fills=[
            ("b",D(1),D(11),"USDT",D("0.011"))])
        venues["okx"].balances.return_value = {"BTC":D("0.999"),"USDT":0}
        venues["binance"].balances.return_value = {"BTC":0,"USDT":D("10.989")}
        record = self.record()
        with tempfile.TemporaryDirectory() as tmp:
            execute(record,venues,Path(tmp)/"run.json")
        self.assertEqual(record["state"], "paired")
        self.assertEqual(record["net_usdt_at_buy_price"], D("0.979"))
        venues["binance"].place.assert_called_once()
        after = {**record["after"], "okx":{"BTC":D(1),"USDT":0}}
        settle(record,after)
        self.assertEqual(record["state"],"attention")

    def test_unknown_buy_never_sends_sell(self):
        record = self.record()
        venues = {"okx":Mock(), "binance":Mock()}
        venues["okx"].place.side_effect = TimeoutError
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(TimeoutError):
            execute(record,venues,Path(tmp)/"run.json")
        self.assertEqual(record["attempted"],["buy"])
        venues["binance"].place.assert_not_called()

    def test_paper_depth_fees_and_rebalance(self):
        record = dict(asset="PAXG", qty="2",rebalance="0.05",rates={
            k:{"buy":"0.001","sell":"0.001"} for k in ("okx","binance")},
            books={"binance":{"asks":[["10","1"],["11","1"]],"bids":[["9","1"]]},
                   "okx":{"bids":[["12","2"]],"asks":[["13","2"]]}})
        plan, = replay_paper(record)
        self.assertEqual(plan["buy_avg"], D("10.5"))
        self.assertEqual(plan["net"], D("2.905"))
        self.assertEqual(sum(row["PAXG"] for row in plan["delta"].values()),0)
