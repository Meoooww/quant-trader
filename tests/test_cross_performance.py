from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from quant_trader.monitoring import cross_performance as perf
from quant_trader.runtime_paths import RuntimePaths


class CrossPerformanceTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = RuntimePaths(Path(self.temp.name)/"var")
        self.config = Path(self.temp.name)/"capital.toml"
        self.config.write_text('[cross_btc]\nquote="200"\nbase="1"\n')
        self.directory = self.paths.cross_journal("demo")
        self.directory.mkdir(parents=True)
        self.record = dict(asset="BTC",mode="open",state="attention",attempted=["buy","sell"],
            books={"binance":{"received_at":"2026-12-01T00:00:00+00:00","bids":[["99","1"]],"asks":[["101","1"]]}},
            plan={"rebalance":"100"}, orders={
                "buy":{"terminal":True,"qty":"1","fills":[["a","1","100","BTC","0.01"]]},
                "sell":{"terminal":True,"qty":"0","fills":[]}})
        self.write()

    def write(self):
        (self.directory/"trade.json").write_text(json.dumps(self.record))

    def sample(self, price="110", at=1800000000000):
        perf.sample("BTC", Decimal(price), at, paths=self.paths, config=self.config)
        return perf.read("BTC", self.paths)

    def test_unhedged_fill_marked_to_market_and_fee_not_counted_twice(self):
        result = self.sample()
        self.assertEqual(Decimal(result["pnl"]), Decimal("8.9"))
        self.assertEqual(Decimal(result["budget"]), Decimal("300"))
        self.assertEqual(Decimal(result["points"][-1]["value"]), Decimal("308.9"))
        self.assertTrue(result["pending"])
        # plan.rebalance is an estimate and must not be subtracted as a real fee.

    def test_paired_fills_use_journal_costs_not_expected_profit(self):
        self.record["state"] = "paired"
        self.record["orders"]["sell"] = {"terminal":True,"qty":"1","fills":[["b","1","105","USDT","1"]]}
        self.record["net_usdt_at_buy_price"] = "999"
        self.write()
        result = self.sample()
        self.assertEqual(Decimal(result["pnl"]), Decimal("2.9"))
        self.assertFalse(result["pending"])

    def test_restart_keeps_baseline_and_no_duplicate_aggregation(self):
        first = self.sample()
        second = self.sample("120",1800000060000)
        self.assertEqual(first["budget"],second["budget"])
        self.assertEqual(len(second["points"]),2)
        self.assertEqual(Decimal(second["pnl"]),Decimal("18.8"))
        self.assertEqual(perf.read("BTC",self.paths),second)

    def test_missing_allocation_keeps_pnl_without_fabricated_equity(self):
        self.config.unlink()
        result = self.sample()
        self.assertIsNone(result["budget"])
        self.assertEqual(result["points"],[])
        self.assertEqual(Decimal(result["pnl"]),Decimal("8.9"))

    def test_changed_allocation_does_not_reset_old_history(self):
        self.sample()
        self.config.write_text('[cross_btc]\nquote="300"\nbase="1"\n')
        with self.assertRaisesRegex(ValueError,"登记资金流"):
            self.sample(at=1800000060000)
        self.assertEqual(perf.read("BTC",self.paths)["budget"],"300")

    def test_paper_zero_trades_remains_zero_despite_original_inventory_moves(self):
        self.paths.paper_wallet.parent.mkdir(parents=True)
        with sqlite3.connect(self.paths.paper_wallet) as db:
            db.execute("CREATE TABLE trades(id INTEGER,ts TEXT,snapshot TEXT)")
        for ts, px in ((1000,"4000"),(2000,"5000")):
            perf.sample("PAXG",Decimal(px),ts,paths=self.paths,config=self.config)
        result=perf.read("PAXG",self.paths)
        self.assertEqual(result["budget"],"360.00")
        self.assertEqual(result["pnl"],"0")

    def test_recovery_fills_count_once_in_performance(self):
        self.record["plan"].update(buy="binance",sell="okx")
        self.record["recoveries"] = [dict(side="sell",client_order_id="recovery",order={
            "order":"new", "terminal":True,"qty":"0.99",
            "fills":[["rf","0.99","108.9","USDT","0.1089"]]})]
        self.record["state"]="paired"
        self.write()
        result=self.sample()
        self.assertEqual(Decimal(result["pnl"]),Decimal("8.7911"))
        self.assertFalse(result["pending"])
        self.assertEqual(self.sample()["pnl"],result["pnl"])

    def test_renderer_never_starts_collector_or_sender(self):
        from quant_trader.monitoring import cross_page, daily_page
        with patch.object(cross_page,"read_performance",return_value=None), patch.object(cross_page,"collect") as collect:
            self.assertIn("等待首次权益估值",cross_page.performance_section("BTC","BTC 模拟盘"))
            collect.assert_not_called()
        with patch.object(daily_page,"render_section",return_value='<section id="daily-digest">原文</section>'):
            self.assertIn('id="daily-digest"',daily_page.render())


if __name__ == "__main__":
    unittest.main()
