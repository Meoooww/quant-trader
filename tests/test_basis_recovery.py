"""Replay the incident, partial hedges, and a lost response during recovery."""
from pathlib import Path
from tempfile import TemporaryDirectory
from support import Case
from unittest.mock import Mock, patch

from quant_trader.execution.basis_ledger import Ledger, client_id
from quant_trader.execution.basis_sizing import size_pair
from quant_trader.execution.basis_recovery import next_action
from basis_fixture import sample, START
from quant_trader.execution.basis_watch import risk_alarm
from quant_trader.execution.okx_demo import reconcile
from quant_trader.gateways.okx.basis_demo import DemoError
from quant_trader.runtime_paths import RuntimePaths
from quant_trader.validation import dec, number


class RecoveryTests(Case):
    def setUp(self):
        super().setUp()
        self.path = self.root / "basis.db"
        self.paths = RuntimePaths(self.root)
        self.patched("quant_trader.execution.basis_accounting.PATHS", new=self.paths)
        self.ledger = Ledger(self.path)
        self.p, self.spot, self.future = sample()
        self.p.update(spot="BTC-USDC", currency="USDC", spot_baseline="0")
        self.spot["bids"] = [["59980", ".2"]]
        self.g = Mock()
        self.tick = START + 20000
        self.g.book.side_effect = lambda _: dict(ts=self.tick, bids=[["60000","100"]], asks=[["60001","100"]])
        for name in ("basis_recovery", "okx_demo"):
            self.patched(f"quant_trader.execution.{name}.now_ms", side_effect=lambda:self.tick)
        self.orders = {}
        self.g.order.side_effect = self.send
        self.g.api.side_effect = self.api
        self.g.account.side_effect = self.account
        self.trade = "incident-recovery"
        self.tolerance = self.patched("quant_trader.execution.okx_demo.residual_tolerance", return_value=dec(0))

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
        return dict(uid="42", balance={"BTC":{"cashBal":number(spot)}},positions=[{"pos":number(short)}] if short else [],pending=[])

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

    def test_unresolved_original_stops_recovery_but_alerts_on_account(self):
        self.seed("0","10")
        original = self.g.api.side_effect
        self.g.api.side_effect = lambda route,params,**kw: [] if route=="trade/orders-history" else original(route,params,**kw)
        report = self.cycle()
        msg = next(e["data"]["message"] for e in report["events"] if e["kind"]=="risk")
        self.assertIn("净敞口 -0.1 BTC",msg)
        self.g.order.assert_not_called()

    def test_sizing_rounds_up_to_first_common_lot_on_different_grids(self):
        self.p.update(spot_step="0.00003", spot_min="0.00013", btc_per_contract="0.0001",
                      contract_step="0.2", contract_min="1", leverage="3", spot_rate="0.001")
        # Common lot is 0.00006 BTC. The first pair above both minima requires three lots.
        self.future["bids"] = [["62000", "1.8"]]
        sized = size_pair(self.p, self.spot, self.future, "100", "1")
        self.assertEqual((sized["qty"], sized["entry_block"]), ("0.00018", ""))
        self.future["bids"] = [["62000", "1.7"]]
        self.assertIn("深度不足", size_pair(self.p, self.spot, self.future, "100", "1")["entry_block"])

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
        self.g.account.return_value = dict(uid="42", balance={"BTC":{"cashBal":tail}}, positions=[], pending=[])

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
                service.store.contains.return_value = False
                risk_alarm(self.ledger, "42", service, self.tick)
                service.publish.assert_called_once()
                self.g.order.assert_not_called()

    def test_cross_strategy_sale_is_excluded_but_unexplained_change_still_blocks(self):
        self.seed(".1", "10")
        self.cycle()
        self.g.account.side_effect = None
        self.g.account.return_value = dict(uid="42", balance={"BTC":{"cashBal":"0.09988012"}},
                                           positions=[{"pos":"-10"}], pending=[])
        with patch("quant_trader.execution.okx_demo.cross_spot_changes",
                   return_value=(dec("-0.00011988"), [{"billId":"proof"}])) as changes:
            report = self.cycle()
            check = next(e["data"] for e in reversed(report["events"]) if "matches" in e["data"])
            self.assertTrue(check["verified_pair"])
            self.assertEqual(check["account_spot_change"], "0.09988012")
            self.assertEqual(check["cross_spot_change"], "-0.00011988")
            self.assertEqual(check["spot_btc"], "0.1")
            self.g.order.assert_not_called()
            self.g.account.return_value["balance"]["BTC"]["cashBal"] = "0.09"
            report = self.cycle()
            check = next(e["data"] for e in reversed(report["events"]) if "matches" in e["data"])
            self.assertFalse(check["matches"])
            self.g.order.assert_not_called()
            # Equal account totals can hide a cross sale offset by an unknown deposit.
            self.g.account.return_value["balance"]["BTC"]["cashBal"] = "0.1"
            report = self.cycle()
            check = next(e["data"] for e in reversed(report["events"]) if "matches" in e["data"])
            self.assertFalse(check["matches"])
            self.g.order.assert_not_called()
            changes.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                self.cycle()
            self.g.order.assert_not_called()
            self.g.account.return_value["uid"] = "wrong-account"
            with self.assertRaisesRegex(ValueError, "所属账户"):
                self.cycle()
