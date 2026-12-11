from argparse import Namespace
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import Mock, patch

from quant_trader.execution import cross_spot as spot
from quant_trader.execution.cross_spot import execute, reconcile, replay_paper, settle


class CrossSpotTest(unittest.TestCase):
    def record(self):
        return dict(id="abc", asset="BTC", plan=dict(buy="okx",sell="binance",qty=D("1"),
                    buy_limit=D("10"),sell_limit=D("11"),rebalance=D("0")), state="attention",
                    before={"okx":{"USDT":10},"binance":{"BTC":1}}, orders={},attempted=[],
                    rates={v:{"buy":"0.001", "sell":"0.001"} for v in ("okx", "binance")},
                    residual_tolerance_usdt="0.02")

    def test_late_fills_do_not_delay_sell(self):
        venues = {"okx":Mock(), "binance":Mock()}
        buy = dict(terminal=True,qty=D("1"),fills=[("a",D(1),D(10),"BTC",D("0.001"))])
        venues["okx"].status.return_value = dict(buy,fills=[])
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
        self.assertTrue(record["accounting_pending"])
        venues["okx"].status.assert_called_once_with("buy", "abcbuy", include_fills=False)
        venues["binance"].status.assert_called_once_with("sell", "abcsell", include_fills=False)
        venues["okx"].balances.assert_not_called()
        venues["binance"].balances.assert_not_called()
        after = {"okx":{"BTC":D(1),"USDT":0}, "binance":{"BTC":0,"USDT":D("10.989")}}
        settle(record,after)
        self.assertEqual(record["state"],"paired")
        self.assertFalse(record["balances_match"])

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


    def paired_orders(self):
        record = self.record()
        record["attempted"] = ["buy", "sell"]
        record["orders"] = {
            "buy":dict(order="1",terminal=True,qty="1",quote="10",fills=[]),
            "sell":dict(order="2",terminal=True,qty="1",quote="11",fills=[]),
        }
        return record

    def test_threshold_boundary_and_zero(self):
        for threshold, state in (("0", "attention"), ("0.011", "attention"), ("0.011001", "paired")):
            with self.subTest(threshold=threshold):
                record = self.paired_orders()
                record["residual_tolerance_usdt"] = threshold
                settle(record)
                self.assertEqual(record["state"], state)
                self.assertEqual(record["residual_usdt"], D("0.011"))
        record["residual_tolerance_usdt"] = "0"
        for row in record["orders"].values():
            row.update(fee="0", fee_ccy="USDT")
        settle(record)
        self.assertEqual(record["state"], "paired")

    def test_live_unknown_or_missing_second_leg_never_released_by_tolerance(self):
        for change in ("live", "missing", "zero", "partial"):
            with self.subTest(change=change):
                record = self.paired_orders()
                if change == "live":
                    record["orders"]["sell"]["terminal"] = False
                elif change == "missing":
                    del record["orders"]["sell"]
                elif change == "zero":
                    record["orders"]["sell"]["qty"] = "0"
                else:
                    record["orders"]["sell"]["qty"] = "0.5"
                settle(record)
                self.assertEqual(record["state"], "attention")

    def test_partial_both_legs_use_actual_quantity(self):
        record = self.paired_orders()
        for row in record["orders"].values():
            row.update(qty="0.5", quote="5", fee="0", fee_ccy="USDT")
        settle(record)
        self.assertEqual(record["state"], "paired")

    def test_explicit_fee_overrides_reserve_and_missing_rates_do_not_guess(self):
        record = self.paired_orders()
        record.pop("rates")
        settle(record)
        self.assertEqual(record["state"], "attention")
        for row in record["orders"].values():
            row.update(fee="0.01", fee_ccy="USDT")
        record["residual_tolerance_usdt"] = "0"
        settle(record)
        self.assertEqual(record["state"], "paired")
        self.assertEqual(record["inventory_change"], 0)

    def test_no_fill_finishes_without_fills_or_fees(self):
        record = self.record()
        record["attempted"] = ["buy"]
        record["orders"]["buy"] = dict(terminal=True, qty="0", fills=[])
        settle(record)
        self.assertEqual(record["state"], "no_fill")

    def test_unknown_sell_only_queries_original_and_keeps_confirmed_buy(self):
        record = self.record()
        venues = {"okx":Mock(), "binance":Mock()}
        venues["okx"].status.return_value = dict(terminal=True, qty="1", fills=[])
        venues["binance"].place.side_effect = TimeoutError
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(TimeoutError):
                execute(record, venues, Path(tmp)/"trade.json")
        self.assertEqual(record["attempted"], ["buy", "sell"])
        venues["binance"].status.return_value = dict(terminal=True, qty="1", fills=[])
        reconcile(record, venues)
        reconcile(record, venues)
        venues["binance"].place.assert_called_once()
        venues["binance"].status.assert_called_once_with("sell", "abcsell", include_fills=False)
        venues["okx"].status.assert_called_once()
        self.assertEqual(record["state"], "paired")

    def test_reserve_does_not_cancel_real_quantity_mismatch(self):
        record = self.paired_orders()
        record["orders"]["sell"].update(qty="0.999", quote="10.989")
        record["residual_tolerance_usdt"] = "0.005"
        settle(record)
        self.assertEqual(record["inventory_change"], 0)
        self.assertEqual(record["state"], "attention")


    def test_new_trade_allowed_while_previous_fills_pending(self):
        previous = self.paired_orders()
        settle(previous)
        self.assertTrue(previous["accounting_pending"])
        profiles = {v:dict(account=v, balance={}, fees={"buy":"0.001", "sell":"0.001"})
                    for v in spot.VENUES}
        plan = dict(previous["plan"], blocked=[], limit_net=D("1"))
        args = Namespace(action="open", asset="BTC", qty=D("1"), rebalance_usdt=D(0))
        with tempfile.TemporaryDirectory() as tmp, patch.object(spot,"DIRECTORY",Path(tmp)), \
                patch.object(spot,"adapters"), patch.object(spot,"account_plan",return_value=(profiles,{},[plan])), \
                patch.object(spot,"execute") as execute_order, patch.object(spot,"residual_tolerance",return_value=D("0.02")):
            path = Path(tmp)/"previous.json"
            spot.write(path, previous)
            spot.dispatch(args)
            execute_order.assert_called_once()
            previous["state"] = "attention"
            spot.write(path, previous)
            with self.assertRaisesRegex(ValueError, "先核对交易"):
                spot.dispatch(args)
            execute_order.assert_called_once()

    def test_retained_spot_includes_threshold_boundary_without_a_sell(self):
        for threshold, state in (("0.109", "attention"), ("0.11", "paired"), ("0.12", "paired")):
            with self.subTest(threshold=threshold):
                record = self.record()
                record["attempted"] = ["buy"]
                record["orders"]["buy"] = dict(terminal=True, qty="0.01", quote="0.1",
                                              fee="0", fee_ccy="BTC", fills=[])
                record["residual_tolerance_usdt"] = threshold
                settle(record)
                self.assertEqual(record["state"], state)
                self.assertEqual(record["retained_spot"], state == "paired")
                self.assertEqual(record["inventory_change"], D("0.01"))
                self.assertEqual(record["residual_usdt"], D("0.11"))

    def test_retained_spot_never_releases_unknown_or_live_sell(self):
        for unknown in (True, False):
            record = self.paired_orders()
            record["residual_tolerance_usdt"] = "100"
            if unknown:
                del record["orders"]["sell"]
            else:
                record["orders"]["sell"].update(terminal=False, qty="0")
            settle(record)
            self.assertEqual(record["state"], "attention")
            self.assertFalse(record["retained_spot"])

    def test_small_buy_ends_without_sending_unnecessary_sell(self):
        record = self.record()
        record["plan"]["qty"] = D("0.001")
        venues = {"okx":Mock(), "binance":Mock()}
        venues["okx"].status.return_value = dict(terminal=True, qty="0.001", quote="0.01",
                                                fee="0", fee_ccy="BTC", fills=[])
        with tempfile.TemporaryDirectory() as tmp:
            execute(record, venues, Path(tmp)/"run.json")
        self.assertTrue(record["retained_spot"])
        self.assertEqual(record["state"], "paired")
        venues["binance"].place.assert_not_called()
