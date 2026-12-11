"""Replay the incident, partial hedges, and a lost response during recovery."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from quant_trader.execution.basis_ledger import Ledger, client_id
from quant_trader.execution.basis_sizing import size_pair
from quant_trader.execution.basis_recovery import next_action
from quant_trader.execution.basis_replay import sample, START
from quant_trader.execution.basis_watch import risk_alarm
from quant_trader.execution.okx_demo import reconcile, residual_tolerance
from quant_trader.gateways.okx.basis_demo import DemoError
from quant_trader.strategies.btc_basis import dec, number


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "basis.db"
        self.ledger = Ledger(self.path)
        self.p, self.spot, self.future = sample()
        self.p.update(spot="BTC-USDC", currency="USDC", spot_baseline="0")
        self.spot["bids"] = [["59980", ".2"]]
        self.g = Mock()
        self.tick = START + 20000
        self.g.book.side_effect = lambda _: dict(ts=self.tick, bids=[["60000","100"]], asks=[["60001","100"]])
        for name in ("basis_recovery", "okx_demo"):
            mock = patch(f"quant_trader.execution.{name}.now_ms", side_effect=lambda:self.tick)
            mock.start()
            self.addCleanup(mock.stop)
        self.orders = {}
        self.g.order.side_effect = self.send
        self.g.api.side_effect = self.api
        self.g.account.side_effect = self.account
        self.trade = "incident-recovery"
        tolerance = patch("quant_trader.execution.okx_demo.residual_tolerance", return_value=dec(0))
        self.tolerance = tolerance.start()
        self.addCleanup(tolerance.stop)

    def send(self, inst, side, qty, px, oid, *, order_type):
        leg = "spot" if inst == self.p["spot"] else "future"
        # IOC cancels with zero executed, market executes but response is lost.
        filled = qty if order_type == "market" else "0"
        self.orders[oid] = (leg, side, qty, filled)
        if order_type == "market":
            raise TimeoutError()
        return {"ordId":oid}

    def api(self, route, params, **kwargs):
        if route == "market/index-tickers":
            return [{"idxPx":"60000" if params["instId"] == "BTC-USD" else "1", "ts":str(self.tick)}]
        if route == "trade/orders-history":
            return [self.row(o) for o in self.orders if self.orders[o][0] == ("spot" if params["instType"] == "SPOT" else "future")]
        oid = params.get("ordId") or params["clOrdId"]
        leg, side, qty, filled = self.orders[oid]
        if route == "trade/order":
            raise DemoError("50013","busy")
        if route != "trade/fills-history":
            raise AssertionError(route)
        if not dec(filled):
            return []
        return [dict(ordId=oid,instId=params["instId"],side=side,ts=str(START+1),tradeId=oid,
                     fillPx="60500",fillSz=filled,fee="0",feeCcy="USDC")]

    def row(self, oid):
        leg, side, qty, filled = self.orders[oid]
        return dict(instId=self.p["spot" if leg=="spot" else "contract"], tdMode="cash" if leg=="spot" else "isolated",
                    clOrdId=oid,ordId=oid,side=side,sz=qty,state="filled" if dec(qty)==dec(filled) else "canceled",
                    accFillSz=filled,uTime=str(START+1))

    def account(self, *_):
        spot = short = dec(0)
        for leg, side, _, filled in self.orders.values():
            delta = dec(filled) * (1 if side=="buy" else -1)
            if leg == "spot":
                spot += delta
            else:
                short += delta
        return dict(balance={"BTC":{"cashBal":number(spot)}},positions=[{"pos":number(short)}] if short else [],pending=[])

    def seed(self, spot, future):
        self.ledger.decide(self.trade,"OKX_DEMO/42",self.p,self.spot,self.future,START)
        self.orders[client_id(self.trade,"spot")] = ("spot","buy",".1",spot)
        self.orders[client_id(self.trade,"future")] = ("future","sell","10",future)

    def cycle(self):
        return reconcile(self.g,Ledger(self.path),self.trade,manage=True)

    def test_partial_future_then_lost_market_response(self):
        self.seed(".1","6")
        self.cycle()
        self.cycle()
        report = self.cycle()
        sent = self.g.order.call_args_list
        self.assertEqual([(c.args[1:3],c.kwargs["order_type"]) for c in sent],
                         [(("sell","0.04"),"ioc"),(("sell","0.04"),"market")])
        self.assertEqual(report["position"]["spot_btc"],dec(".06"))
        self.assertEqual(report["position"]["exposure_btc"],0)
        self.cycle()
        self.assertEqual(self.g.order.call_count,2)

    def test_old_short_is_bought_back_and_closed(self):
        self.seed("0","10")
        for _ in range(3):
            report = self.cycle()
        self.assertEqual(self.g.order.call_args.args[1:3],("buy","10"))
        self.assertTrue(report["position"]["settlement"])
        self.assertNotIn("paired", [e["kind"] for e in report["events"]])
        self.assertIn("已退出空仓", report["events"][-1]["notice"])
        self.assertIsNone(self.ledger.active("OKX_DEMO/42"))

    def test_unresolved_original_stops_recovery_but_alerts_on_account(self):
        self.seed("0","10")
        original = self.g.api.side_effect
        self.g.api.side_effect = lambda route,params,**kw: [] if route=="trade/orders-history" else original(route,params,**kw)
        report = self.cycle()
        msg = next(e["data"]["message"] for e in report["events"] if e["kind"]=="risk")
        self.assertIn("净敞口 -0.1 BTC",msg)
        self.g.order.assert_not_called()
        service = Mock()
        service.store.rows.return_value = []
        risk_alarm(self.ledger,"42",service,START+14999)
        service.publish.assert_not_called()
        risk_alarm(self.ledger,"42",service,START+15000)
        self.assertEqual(service.publish.call_args.args[0].priority,1)

    def test_size_from_budget_and_depth_includes_btc_fee(self):
        self.p.update(spot_min="0.00001",spot_step="0.00000001",leverage="3",
                      btc_per_contract="0.0001",contract_min="0.1",contract_step="0.1",spot_rate="0.001",
                      future_rate="0.0005",delivery_rate="0.0001")
        self.future["bids"] = [["62000","10000"]]
        for budget in ("5","1000"):
            sized = size_pair(self.p,self.spot,self.future,budget,"0")
            self.assertEqual(sized["entry_block"],"")
            self.assertLessEqual(dec(sized["capital"]),dec(budget))
            self.assertGreater(dec(sized["qty"]),dec("0.00001"))
            tail = dec(sized["expected_net"])-dec(sized["qty"])
            self.assertTrue(0 <= tail < dec(self.p["spot_step"]))
        # Only 0.0006 BTC can be hedged in this order book.
        self.future["bids"] = [["62000","6"]]
        sized = size_pair(self.p,self.spot,self.future,"1000","0")
        self.assertEqual(dec(sized["qty"]),dec("0.0006"))
        self.p.update(sized,execution="spot-first",residual_tolerance_usd="0.01",residual_price_usd="60000")
        state = Mock(plan=self.p, orders={"first":{}}, exposure=dec(sized["expected_net"]),
                     fees=dec(0),spot_flow=-dec(sized["spot_order_qty"])*60000,start=START)
        self.g.book.return_value = self.future
        self.g.book.side_effect = None
        self.tick = START
        action,_ = next_action(self.g,state,START+5000)
        self.assertEqual(action[:3],("future","sell",dec(6)))
        self.p["residual_tolerance_usd"] = "0"
        self.future["asks"] = [["62001", "6"]]
        action,_ = next_action(self.g,state,START+5000)
        self.assertEqual(action[:2], ("spot", "sell"))

    def seed_recovery_tail(self, tail="0.00000000989", *, recovered=True):
        self.p.update(sizing="cash-depth", fee_type="0", spot_step="0.00000001")
        self.seed(".1", "0")
        buy = client_id(self.trade, "spot")
        future = client_id(self.trade, "future")
        self.ledger.record(self.trade, "buy-fill", "fill", START+1, oid=buy,
                           qty=".1", px="60000", fee="0", fee_ccy="USDC")
        self.ledger.record(self.trade, "future-cancel", "status", START+2,
                           oid=future, status="cancelled")
        if recovered:
            oid = "exit"
            qty = number(dec(".1")-dec(tail))
            self.ledger.record(self.trade, "exit-order", "order", START+3,
                               oid=oid, leg="spot", side="sell", qty=qty,
                               source="recovery", reason="exit", order_type="ioc")
            self.ledger.record(self.trade, "exit-fill", "fill", START+4,
                               oid=oid, qty=qty, px="60000", fee="0", fee_ccy="USDC")
        self.g.account.side_effect = None
        self.g.account.return_value = dict(balance={"BTC":{"cashBal":tail}}, positions=[], pending=[])

    def test_confirmed_dust_releases_trade_silently_and_preserves_quantity(self):
        self.tolerance.return_value = dec("0.01")
        self.seed_recovery_tail()
        report = self.cycle()
        check = next(e["data"] for e in reversed(report["events"]) if "matches" in e["data"])
        self.assertTrue(check["residual_accepted"])
        self.assertFalse(check["verified_pair"])
        self.assertEqual(report["position"]["exposure_btc"], dec("0.00000000989"))
        self.assertIsNone(report["position"]["settlement"])
        self.assertIsNone(self.ledger.active("OKX_DEMO/42"))
        self.assertEqual(report["events"][-1]["kind"], "residual")
        self.assertIsNone(report["events"][-1]["notice"])
        self.g.order.assert_not_called()
        service = Mock()
        service.store.rows.return_value = []
        risk_alarm(self.ledger, "42", service, self.tick)
        service.publish.assert_not_called()
        # A second trade uses its own balance baseline, not accumulated old tails.
        self.trade = "second-trade"
        self.p["spot_baseline"] = "0.5"
        self.seed_recovery_tail()
        self.g.account.return_value["balance"]["BTC"]["cashBal"] = "0.50000000989"
        self.cycle()
        self.assertIsNone(self.ledger.active("OKX_DEMO/42"))

    def test_dust_exemption_requires_known_orders_matching_account_and_below_limit(self):
        for case in ("account-pending", "local-pending", "mismatch", "at-limit", "disabled", "short"):
            with self.subTest(case=case), TemporaryDirectory() as tmp:
                self.path = Path(tmp)/"basis.db"
                self.ledger = Ledger(self.path)
                self.g.api.side_effect = self.api
                self.tolerance.return_value = dec("0.06" if case == "at-limit" else "0" if case == "disabled" else "0.01")
                self.seed_recovery_tail("0.000001" if case == "at-limit" else "0.00000000989")
                acct = self.g.account.return_value
                if case == "account-pending":
                    acct["pending"] = [{"ordId":"external"}]
                elif case == "local-pending":
                    self.ledger.record(self.trade, "unknown-order", "order", START+5,
                                       oid="unknown", leg="spot", side="buy", qty=".1")
                    self.g.api.side_effect = TimeoutError()
                elif case == "mismatch":
                    acct["balance"]["BTC"]["cashBal"] = "0.000000009"
                elif case == "short":
                    acct["positions"] = [{"pos":"-1"}]
                report = self.cycle()
                check = next(e["data"] for e in reversed(report["events"]) if "matches" in e["data"])
                self.assertFalse(check["residual_accepted"])
                self.assertEqual(self.ledger.active("OKX_DEMO/42"), self.trade)
                service = Mock()
                service.store.rows.return_value = []
                risk_alarm(self.ledger, "42", service, self.tick)
                service.publish.assert_called_once()
                self.g.order.assert_not_called()

    def test_paired_tail_is_silent_but_larger_tail_resumes_alarm(self):
        self.tolerance.return_value = dec("0.01")
        self.seed_recovery_tail("0.05000001")
        oid = client_id(self.trade, "future")
        self.ledger.record(self.trade, "future-fill", "fill", START+5,
                           oid=oid, qty="5", px="61000", fee="0", fee_ccy="USDC")
        self.g.account.return_value["positions"] = [{"pos":"-5"}]
        report = self.cycle()
        self.assertTrue(report["events"][-1]["data"]["residual_accepted"])
        self.assertEqual(self.ledger.active("OKX_DEMO/42"), self.trade)
        self.g.order.assert_not_called()
        service = Mock()
        service.store.rows.return_value = []
        risk_alarm(self.ledger, "42", service, self.tick)
        service.publish.assert_not_called()
        self.tolerance.return_value = dec("0.0001")
        self.cycle()
        risk_alarm(self.ledger, "42", service, self.tick)
        service.publish.assert_called_once()

    def test_stale_price_cannot_accept_tail(self):
        self.tolerance.return_value = dec("0.01")
        self.seed_recovery_tail()
        self.g.api.side_effect = lambda *a, **kw: [{"idxPx":"60000", "ts":str(self.tick-60000)}]
        with self.assertRaisesRegex(ValueError, "估值过期"):
            self.cycle()
        self.assertEqual(self.ledger.active("OKX_DEMO/42"), self.trade)


class ToleranceConfigTests(unittest.TestCase):
    def test_load_validate_and_reread_config(self):
        with TemporaryDirectory() as tmp, patch("quant_trader.execution.okx_demo.ROOT", Path(tmp)):
            path = Path(tmp)/"configs/local/okx-demo.toml"
            self.assertEqual(residual_tolerance(), 0)
            path.parent.mkdir(parents=True)
            for value in ("0.01", "0.02", "0"):
                path.write_text(f'[basis]\nresidual_tolerance_usd = "{value}"\n')
                self.assertEqual(residual_tolerance(), dec(value))
            for value in ("-1", "NaN", "Infinity", "invalid"):
                path.write_text(f'[basis]\nresidual_tolerance_usd = "{value}"\n')
                with self.assertRaises(ValueError):
                    residual_tolerance()
