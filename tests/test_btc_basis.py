from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest
import time
from unittest.mock import Mock

from quant_trader.execution.basis_ledger import Ledger, client_id
from quant_trader.execution.basis_replay import START, replay, sample
from quant_trader.strategies.btc_basis import dec
from quant_trader.notifications.models import DeliveryError
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store


class BasisAcceptance(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Ledger(Path(tmp.name) / "paper.sqlite3")

    def test_zero_fill_rejection_and_close_are_silent(self):
        plan, spot, future = sample()
        self.ledger.decide("empty", "demo", plan, spot, future, START)
        for leg in ("spot", "future"):
            self.ledger.record("empty", leg, "status", START,
                               oid=client_id("empty", leg), status="rejected")
        self.ledger.record("empty", "closed", "close", START, fx="1")
        service = Mock()
        self.ledger.publish(service, "empty")
        service.publish.assert_not_called()
        self.assertFalse(any(e["notice"] for e in self.ledger.inspect("empty")["events"]))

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

    def test_skips_are_auditable(self):
        for name in ("thin", "low", "zero", "stale"):
            r = replay(self.ledger, name)
            self.assertTrue(r["decision"]["reason"])
            self.assertFalse(r["events"])
            if name == "thin":
                self.assertEqual(r["decision"]["available_btc"], "0.09")
            if name in ("low","zero"):
                self.assertEqual(r["decision"]["edge_usd"], "-16" if name=="low" else "0")

    def test_insufficient_cash_records_profitable_skip(self):
        plan, spot, future = sample()
        plan.update(currency="USDC", available_cash="0")
        result = self.ledger.decide("unfunded", "demo", plan, spot, future, START)
        self.assertEqual(result["edge_usd"], "24")
        self.assertIn("可用 0 USDC", result["reason"])
        self.assertEqual(self.ledger.state("unfunded").orders, {})
        self.assertIsNone(self.ledger.active("demo"))

    def test_recovery_and_manual_reduction(self):
        r = replay(self.ledger, "partial")
        orders = r["position"]["orders"]
        self.assertEqual(len(orders), 3)
        self.assertEqual(orders[client_id(r["id"], "future")]["remaining"], 4)
        self.assertEqual(r["position"]["short_btc"], dec(".06"))
        self.assertEqual(r["position"]["exposure_btc"], 0)
        rejected = next(e for e in r["events"] if e["kind"]=="status")
        self.assertIn("0.04 BTC 多头未对冲", rejected["notice"])
        self.assertEqual(json.loads(rejected["notice"])["category"], "error")
        self.assertEqual(r, replay(Ledger(self.ledger.path), "partial"))

    def test_margin_warning_and_liquidation(self):
        r = replay(self.ledger, "liquidation")
        marks = [e for e in r["events"] if e["kind"]=="mark"]
        self.assertEqual(sum(bool(e["notice"]) for e in marks), 1)
        self.assertGreater(dec(marks[-1]["data"]["maintenance_gap"]), 0)
        self.assertTrue(r["position"]["liquidated"])
        for event in r["events"]:
            if event["notice"]:
                category = "alert" if event["kind"] in ("mark", "liquidation") else "trade"
                self.assertEqual(json.loads(event["notice"])["category"], category)
        self.assertEqual(r["position"]["exposure_btc"], dec(".1"))
        self.assertIsNone(r["position"]["settlement"])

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

    def test_delivery_failure_retries_without_replaying_fills(self):
        report = replay(self.ledger, "partial")
        channel = Mock()
        channel.send.side_effect = [DeliveryError("timeout", retryable=True), "receipt"]
        service = NotificationService(Store(self.ledger.path.with_name("notifications.db")), {"test": channel})
        self.ledger.publish(service, report["id"])
        self.ledger.publish(service, report["id"])
        tasks = service.store.rows()
        self.assertEqual(len(tasks), sum(bool(e["notice"]) for e in report["events"]))
        now = time.time()
        service.process_once("test", now)
        retry = next(row for row in service.store.rows() if row["attempts"])
        self.assertEqual((retry["status"], retry["error"]), ("pending","timeout"))
        service.process_once("test", now + 6)
        retried = service.store.rows(retry["event_id"])[0]
        self.assertEqual((retried["status"], retried["attempts"]), ("accepted",2))
        self.assertEqual(self.ledger.state(report["id"]).exposure, 0)
