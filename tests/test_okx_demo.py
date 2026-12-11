from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from quant_trader.execution.basis_ledger import Ledger
from quant_trader.execution.basis_replay import sample, START
from quant_trader.strategies.btc_basis import dec

try:
    from quant_trader.execution.okx_demo import opening, reconcile
    from quant_trader.gateways.okx.basis_demo import DemoGateway, DemoError
except ModuleNotFoundError as exc:
    if exc.name != "vnpy_okx":
        raise
    DemoGateway = None


@unittest.skipUnless(DemoGateway, "install okx-demo extra")
class DemoTests(unittest.TestCase):
    @patch("quant_trader.execution.okx_demo.residual_tolerance", return_value=dec("0.01"))
    def test_verified_fee_tail_still_records_mark_without_trading(self, tolerance):
        from quant_trader.execution.basis_ledger import client_id
        plan, spot, future = sample()
        plan.update(currency="USDC", capital="8100", spot="BTC-USDC", contract="BTC-USD_UM-261225",
                    spot_baseline="1", sizing="cash-depth", fee_type="0",
                    spot_order_qty="0.10010011", spot_step="0.00000001", spot_min="0.00001")
        spot["asks"] = [["60000", "1"]]
        with TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp)/"demo.db")
            result = ledger.decide("tail", "OKX_DEMO/11", plan, spot, future, START)
            self.assertFalse(result["reason"])
            ledger.record("tail", "spot-fill", "fill", START, oid=client_id("tail", "spot"),
                          qty="0.10010011", px="60000", fee="0.00010010011", fee_ccy="BTC")
            ledger.record("tail", "future-fill", "fill", START, oid=client_id("tail", "future"),
                          qty=str(dec(plan["qty"])/dec(plan["btc_per_contract"])),
                          px="60600", fee="1", fee_ccy="USDC")
            gw = Mock()
            gw.account.return_value = dict(uid="11", pending=[], balance={"BTC":{"cashBal":"1.10000000989"}},
                positions=[dict(pos=str(-dec(plan["qty"])/dec(plan["btc_per_contract"])),
                                margin="1000", upl="10", mmr="10", markPx="60500", uTime=str(START))])
            gw.book.return_value = {"bids":[["60100","1"]]}
            with patch("quant_trader.execution.okx_demo.now_ms", return_value=START+1000):
                report = reconcile(gw, ledger, "tail")
            self.assertEqual([e["data"]["spot_px"] for e in report["events"] if e["kind"] == "mark"], ["60100"])
            gw.order.assert_not_called()
            check = next(e["data"] for e in reversed(report["events"]) if "fee_tail" in e["data"])
            self.assertTrue(check["fee_tail"])
            self.assertEqual(check["residual_tolerance_usd"], "0.01")
            self.assertFalse(any(e["kind"] == "risk" for e in report["events"]))
            tolerance.return_value = dec(0)
            with patch("quant_trader.execution.okx_demo.now_ms", return_value=START+2000):
                strict = reconcile(gw, ledger, "tail")
            check = next(e["data"] for e in reversed(strict["events"]) if "fee_tail" in e["data"])
            self.assertFalse(check["fee_tail"])
            self.assertTrue(any(e["kind"] == "risk" for e in strict["events"]))

    @patch("quant_trader.gateways.okx.basis_demo.time.sleep")
    @patch("quant_trader.gateways.okx.basis_demo.requests.request")
    def test_account_read_recovers_from_tls_eof(self, request, sleep):
        from requests.exceptions import SSLError
        with TemporaryDirectory() as tmp, patch("quant_trader.gateways.okx.basis_demo.ROOT", Path(tmp)):
            gateway = DemoGateway(None)
        gateway.signer = Mock()
        response = Mock()
        response.json.return_value = {"code": "0", "data": [{"uid": "123"}]}
        eof = SSLError("UNEXPECTED_EOF_WHILE_READING")
        request.side_effect = [eof, eof, eof, response]
        self.assertEqual(gateway.api("account/config"), [{"uid": "123"}])
        self.assertEqual(gateway.signer.sign.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        request.reset_mock(side_effect=True)
        request.side_effect = eof
        with self.assertRaises(SSLError):
            gateway.api("account/config")
        self.assertEqual(request.call_count, 4)

    @patch("quant_trader.gateways.okx.basis_demo.time.sleep")
    @patch("quant_trader.gateways.okx.basis_demo.requests.request")
    def test_retry_exclusions_and_budget(self, request, sleep):
        from requests.exceptions import SSLError, Timeout
        with TemporaryDirectory() as tmp, patch("quant_trader.gateways.okx.basis_demo.ROOT", Path(tmp)):
            gateway = DemoGateway(None)
        gateway.signer = Mock()
        for route, body, error in (("trade/order", {"side": "sell"}, Timeout()),
                                   ("account/config", None, SSLError("CERTIFICATE_VERIFY_FAILED")),
                                   ("account/config", None, Timeout())):
            with self.subTest(route=route, error=error), patch(
                    "quant_trader.gateways.okx.basis_demo.time.monotonic", side_effect=[0, 8]):
                request.reset_mock()
                request.side_effect = error
                with self.assertRaises(type(error)):
                    gateway.api(route, body=body)
                self.assertEqual(request.call_count, 1)
                sleep.assert_not_called()

    def test_network_config_with_environment_credentials(self):
        with TemporaryDirectory() as tmp, patch("quant_trader.gateways.okx.basis_demo.ROOT", Path(tmp)), patch.dict(
                "os.environ", {"OKX_DEMO_KEY": "env-key"}):
            path = Path(tmp) / "configs/local/okx-demo.toml"
            path.parent.mkdir(parents=True)
            path.write_text("[network]\naccount_config_retries = 0\n")
            gateway = DemoGateway(None)
            self.assertEqual(gateway.account_config_retries, 0)
            self.assertEqual(gateway.signer.key, "env-key")
            path.write_text("[network]\naccount_config_retries = 4\n")
            with self.assertRaisesRegex(ValueError, "account_config_retries"):
                DemoGateway(None)

    def test_demo_header_and_currency(self):
        gateway = DemoGateway(None)
        gateway.signer.key, gateway.signer.secret, gateway.signer.passphrase = "demo", b"test", "test"
        with patch("quant_trader.gateways.okx.basis_demo.requests.request") as request:
            request.return_value.json.return_value = {"code":"0","data":[{"sCode":"0","ordId":"1"}]}
            for inst, side, mode in (("BTC-USDC","buy","cash"),("BTC-USD_UM-261225","sell","isolated")):
                gateway.order(inst,side,"1","60000","test")
                call = request.call_args.kwargs
                self.assertEqual(call["headers"]["x-simulated-trading"], "1")
                self.assertFalse(call["allow_redirects"])
                import json
                data = json.loads(call["data"])
                self.assertEqual(data["tdMode"],mode)
                if mode == "cash":
                    self.assertEqual(data["tradeQuoteCcy"],"USDC")
                else:
                    self.assertEqual(data["posSide"],"net")
            with self.assertRaises(ValueError):
                gateway.order("BTC-USDT-SWAP","sell","1","60000","test")

    def test_timeout_does_not_resubmit_and_usdc_fills_reconcile(self):
        plan, spot, future = sample()
        plan.update(currency="USDC", spot="BTC-USDC", contract="BTC-USD_UM-261225",
                    leverage="2",spot_baseline="1",spot_rate="0.0005",future_rate="0.0005",delivery_rate="0.0001")
        spot["asks"]=[["60000",".1"]]
        spot["bids"] = [["59990",".1"]]
        gw = Mock()
        gw.book.return_value = future
        gw.books.return_value=(spot,future)
        acct=dict(uid="11",fee_type="1",pending=[],positions=[],balance={"USDC":{"availBal":"100000"}})
        sent = {}
        def send(inst,side,qty,px,oid,*,order_type):
            sent[oid] = (inst,side,qty,px)
            if side == "sell":
                raise TimeoutError()
            return {"ordId":oid}
        gw.order.side_effect=send
        settled = False
        def api(route,params,**kwargs):
            if route=="market/index-tickers":
                return [{"idxPx":"1","ts":str(START)}]
            if route=="trade/order":
                oid=params.get("clOrdId") or params["ordId"]
                inst,side,qty,px=sent[oid]
                if side=="sell" and not settled:
                    raise DemoError("51603","order not found")
                return [dict(instId=inst,ordId=oid,clOrdId=oid,side=side,sz=qty,state="filled",
                             tdMode="isolated" if side=="sell" else "cash",accFillSz=qty,uTime=START)]
            if route == "trade/orders-history":
                return []
            oid=params["ordId"]
            inst,side,qty,px=sent[oid]
            return [dict(instId=inst,ordId=oid,side=side,tradeId="123",ts=START,fillPx=px,
                         fillSz=qty,fee="-1",feeCcy="USDC")]
        gw.api.side_effect=api
        gw.account.return_value=dict(uid="11", pending=[],positions=[],balance={"BTC":{"cashBal":"1.1"}})
        with TemporaryDirectory() as tmp, patch("quant_trader.execution.okx_demo.DEMO_BUDGET_USD", dec(10000)), patch("quant_trader.execution.basis_recovery.now_ms",return_value=START), patch("quant_trader.execution.okx_demo.now_ms",return_value=START), patch(
              "quant_trader.execution.okx_demo.load_benchmark",return_value={"rate":"0.0365"}):
            ledger=Ledger(Path(tmp)/"demo.db")
            r=opening(gw,plan,acct,ledger,None)
            self.assertEqual(r["position"]["exposure_btc"],dec(".1"))
            self.assertEqual(len(r["position"]["pending"]),1)
            with self.assertRaisesRegex(ValueError,"已有交易"):
                opening(gw,plan,acct,ledger,None)
            settled=True
            gw.account.return_value["positions"]=[{"pos":"-10"}]
            gw.book.return_value={"bids":[["61000","1"]]}
            r=reconcile(gw,Ledger(ledger.path),r["id"])
            self.assertEqual(gw.order.call_count,2)
            self.assertEqual(r["position"]["exposure_btc"],0)
            self.assertEqual(r["position"]["quote_fees"],2)
            self.assertIn("cash_usdc",r["position"])
            self.assertTrue(next(e["data"]["matches"] for e in reversed(r["events"]) if "matches" in e["data"]))
            r = reconcile(gw,ledger,r["id"])
            notices = [e["notice"] for e in r["events"] if e["kind"] == "paired"]
            self.assertEqual(len(notices),1)
            self.assertIn("双腿已配平", notices[0])
