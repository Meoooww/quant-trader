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
        gw.account.return_value=dict(pending=[],positions=[],balance={"BTC":{"cashBal":"1.1"}})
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
