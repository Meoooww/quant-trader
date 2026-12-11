import fcntl
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from quant_trader.execution import cross_spot as spot
from quant_trader.execution.cross_accounting import backfill


class CrossAccountingTests(unittest.TestCase):
    def setUp(self):
        self.record = dict(id="a"*24, mode="open", asset="BTC", attempted=["buy", "sell"],
            accounts={"okx":"1", "binance":"2"}, state="attention",
            plan=dict(buy="okx", sell="binance", qty="1", buy_limit="10", sell_limit="11", rebalance="0"),
            rates={v:{"buy":"0.001", "sell":"0.001"} for v in spot.VENUES},
            residual_tolerance_usdt="0.02",
            orders={"buy":dict(order="10", terminal=True, qty="1", quote="10", fills=[]),
                    "sell":dict(order="20", terminal=True, qty="1", quote="11", fills=[])})
        spot.settle(self.record)
        self.venues = {v:Mock() for v in spot.VENUES}
        for v in self.venues:
            self.venues[v].account_id.return_value = self.record["accounts"][v]
        self.venues["okx"].fills.return_value = [("1","1","10","BTC","0.001")]
        self.venues["binance"].fills.return_value = [("2","1","11","USDT","0.011")]
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.path = self.directory/(self.record["id"]+".json")
        spot.write(self.path, self.record)
        self.patcher = patch.object(spot, "adapters", return_value=self.venues)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def read(self):
        return json.loads(self.path.read_text())

    def test_missing_or_failed_fills_do_not_block_and_retry_is_idempotent(self):
        self.venues["okx"].fills.side_effect = [TimeoutError, [], [("1","1","10","BTC","0.001")]]
        for _ in range(2):
            backfill(self.directory)
            r = self.read()
            self.assertEqual(r["state"], "paired")
            self.assertTrue(r["accounting_pending"])
        backfill(self.directory)
        r = self.read()
        self.assertEqual(r["state"], "paired")
        self.assertFalse(r["accounting_pending"])
        self.assertFalse(r["pnl_estimated"])
        self.assertEqual(r["net_usdt_at_buy_price"], "0.979")
        original = self.path.read_text()
        backfill(self.directory)
        self.assertEqual(self.path.read_text(), original)
        self.venues["okx"].place.assert_not_called()

    def test_real_fee_above_limit_reopens_attention(self):
        self.venues["okx"].fills.return_value = [("1","1","10","BTC","0.01")]
        backfill(self.directory)
        self.assertEqual(self.read()["state"], "attention")
        self.assertFalse(self.read()["accounting_pending"])

    def test_duplicate_fills_never_booked(self):
        self.venues["okx"].fills.return_value = [("1","0.5","5","BTC","0")]*2
        backfill(self.directory)
        self.assertEqual(self.read()["orders"]["buy"]["fills"], [])
        self.assertTrue(self.read()["accounting_pending"])

    def test_network_fetch_does_not_hold_execution_lock(self):
        def fetch(*args):
            with (self.directory/"lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return [("1","1","10","BTC","0.001")]
        self.venues["okx"].fills.side_effect = fetch
        backfill(self.directory)
        self.assertFalse(self.read()["accounting_pending"])

    def test_changed_order_is_not_overwritten(self):
        def fetch(*args):
            r = self.read()
            r["orders"]["buy"]["order"] = "changed"
            spot.write(self.path, r)
            return [("1","1","10","BTC","0.001")]
        self.venues["okx"].fills.side_effect = fetch
        backfill(self.directory)
        r = self.read()
        self.assertEqual(r["orders"]["buy"]["order"], "changed")
        self.assertEqual(r["orders"]["buy"]["fills"], [])

    def test_wrong_account_does_not_import_fills(self):
        self.venues["okx"].account_id.return_value = "wrong"
        backfill(self.directory)
        self.venues["okx"].fills.assert_not_called()
        self.assertTrue(self.read()["accounting_pending"])

    def test_recovery_backfill_keeps_original_sell_and_sums_both(self):
        self.record["orders"]["sell"].update(qty="0.4",quote="4.4",fee="0.0044",fee_ccy="USDT")
        self.record["recoveries"]=[dict(side="sell",client_order_id="r1",order={
            "order":"30","terminal":True,"qty":"0.599","quote":"6.589",
            "fee":"0.006589","fee_ccy":"USDT","fills":[]})]
        spot.settle(self.record)
        spot.write(self.path,self.record)
        def fills(side, oid):
            if oid=="20":return [("f20","0.4","4.4","USDT","0.0044")]
            return [("f30","0.599","6.589","USDT","0.006589")]
        self.venues["binance"].fills.side_effect=fills
        backfill(self.directory)
        result=self.read()
        self.assertEqual(result["orders"]["sell"]["order"],"20")
        self.assertEqual(result["state"],"paired")
        self.assertFalse(result["accounting_pending"])
        self.assertEqual(result["net_usdt_at_buy_price"],"0.978011")
        old=self.path.read_text();backfill(self.directory)
        self.assertEqual(self.path.read_text(),old)
