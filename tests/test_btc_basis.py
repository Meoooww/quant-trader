from support import Case
from quant_trader.monitoring.basis_performance import performance

from quant_trader.execution.basis_ledger import Ledger, client_id
from basis_fixture import START, replay, sample
from quant_trader.strategies.btc_basis import dec


class BasisAcceptance(Case):
    def setUp(self):
        super().setUp()
        self.ledger = Ledger(self.root / "paper.sqlite3")

    def test_executable_depth_and_actual_settlement(self):
        report = replay(self.ledger, "normal")
        self.assertEqual([report["decision"][k] for k in ("spot_avg", "future_avg", "net_usd", "edge_usd")],
                         ["60000", "60600", "48", "24"])
        settlement = report["position"]["settlement"]
        for field, value in dict(spot_pnl=248, future_pnl=-190, fees=12, net_usd=46,
                                 edge_usd=22, end_usd=8046, bond_usd=24).items():
            self.assertEqual(settlement[field], value)
        self.assertEqual(report["position"]["exposure_btc"], 0)
        self.assertEqual(report["position"]["margin_allocation"], 0)
        self.assertEqual(replay(self.ledger, "normal"), report)
        with self.ledger.connection() as db:
            result = performance(db, report["scope"], START + 40 * 86400_000)
        self.assertEqual((dec(result["pnl"]), dec(result["budget"])), (46, 8000))

    def test_cash_and_original_fee_currency(self):
        plan, spot, future = sample()
        self.ledger.decide("t", "scope", plan, spot, future, START)
        self.ledger.record("t", "1", "fill", START, oid=client_id("t","spot"), qty=".1", px="60000",
                           fee=".0001", fee_ccy="BTC")
        self.assertEqual(self.ledger.state("t").spot, dec(".0999"))
        self.assertEqual(self.ledger.state("t").spot_flow, -6000)
        self.assertTrue(self.ledger.decide("next", "scope", plan, spot, future, START)["reason"])
        with self.assertRaises(ValueError):
            self.ledger.record("t", "overdraft", "transfer", START, amount="501")
        self.ledger.record("t", "fund", "transfer", START, amount="200")
        self.assertEqual(self.ledger.state("t").report()["cash_usdt"], 2000)

    def test_duplicate_conflict_rolls_back(self):
        r = replay(self.ledger, "normal")
        e = next(e for e in r["events"] if e["kind"]=="fill")
        with self.assertRaisesRegex(ValueError, "不同内容"):
            self.ledger.record(r["id"],e["key"],"fill",e["ts"],**dict(e["data"],px="60001"))
        self.assertEqual(self.ledger.inspect(r["id"]), r)
