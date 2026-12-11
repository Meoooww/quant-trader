import json
import sqlite3
import unittest
from decimal import Decimal

from quant_trader.monitoring.basis_performance import performance


class StrategyPerformance(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE trades(id TEXT,scope TEXT,start INTEGER,input TEXT);
            CREATE TABLE events(seq INTEGER PRIMARY KEY,trade TEXT,kind TEXT,ts INTEGER,data TEXT);
        """)
        self.plan = dict(budget_usd="1000", capital="150", margin="40", reserve="10",
                         currency="USDC", fx="1", btc_per_contract="1", warn_ratio="1.5",
                         spot="BTC-USDC", contract="BTC-FUTURE")
        self.trade("one", 1000)

    def trade(self, name, ts, scope="ours"):
        self.db.execute("INSERT INTO trades VALUES (?,?,?,?)",
                        (name, scope, ts, json.dumps({"plan": self.plan})))

    def event(self, kind, ts=2000, trade="one", **data):
        self.db.execute("INSERT INTO events(trade,kind,ts,data) VALUES (?,?,?,?)",
                        (trade, kind, ts, json.dumps(data)))

    def fill(self, oid, leg, side, qty, px, fee="0", fee_ccy="USDC", ts=2000, trade="one"):
        self.event("order", ts, trade, oid=oid, leg=leg, side=side, qty=qty)
        self.event("fill", ts, trade, oid=oid, qty=qty, px=px, fee=fee, fee_ccy=fee_ccy)

    def mark(self, spot="110", future="112", ts=3000, trade="one"):
        self.event("mark", ts, trade, spot_px=spot, px=future, equity="40", maintenance="1")

    def result(self, now=4000):
        return performance(self.db, "ours", now)

    def test_only_strategy_fills_with_both_kinds_of_fee(self):
        self.fill("s", "spot", "buy", "1", "100", ".01", "BTC")
        self.fill("f", "future", "sell", "1", "105", "1")
        self.mark()
        self.trade("foreign", 1500, "another-strategy")
        self.fill("other", "spot", "buy", "10", "1000", trade="foreign")
        result = self.result()
        self.assertEqual(Decimal(result["pnl"]), Decimal(".9"))
        self.assertEqual(Decimal(result["points"][-1]["value"]), Decimal("1000.9"))
        self.assertFalse(result["pending"])

    def test_residual_remains_valued_after_new_trade(self):
        self.fill("s", "spot", "buy", "1", "100", ".01", "BTC")
        self.fill("exit", "spot", "sell", ".98", "110", "1")
        self.event("residual", spot_btc=".01", residual_usd="1.1")
        self.trade("two", 2500)
        self.fill("s2", "spot", "buy", "1", "120", ts=2500, trade="two")
        self.mark("120", "120", trade="two")
        self.assertEqual(Decimal(self.result()["pnl"]), Decimal("8"))

    def test_closed_pnl_and_initial_budget_not_each_trade_capital(self):
        self.fill("s", "spot", "buy", "1", "100")
        self.fill("exit", "spot", "sell", "1", "110", "1", ts=3000)
        self.plan["rate"] = "0"
        self.db.execute("UPDATE trades SET input=?", (json.dumps({"plan": self.plan}),))
        self.event("close", 3500, fx="1")
        self.trade("two", 3600)
        self.assertEqual(Decimal(self.result()["pnl"]), Decimal("9"))
        self.assertEqual(self.result()["budget"], "1000")
        self.assertEqual(self.result()["start"], 1000)

    def test_missing_marks_do_not_extend_floating_pnl_to_now(self):
        self.fill("s", "spot", "buy", "1", "100")
        result = self.result(now=1000000)
        self.assertTrue(result["stale"])
        self.assertEqual(result["asof"], 2000)
        self.mark(ts=20_000_000)
        self.assertTrue(self.result(now=20_000_001)["points"][-1]["gap"])

    def test_empty_budget_period_is_flat_and_unknown_order_is_flagged(self):
        self.assertEqual(self.result()["pnl"], "0")
        self.event("order", oid="unknown", leg="spot", side="buy", qty="1")
        self.event("status", oid="unknown", status="unknown")
        self.assertTrue(self.result()["pending"])

    def test_missing_budget_does_not_fall_back_to_account_equity(self):
        self.db.execute("DELETE FROM trades")
        self.assertIsNone(self.result())


if __name__ == "__main__":
    unittest.main()
