"""USDT spot orders in the OKX simulated account."""
from quant_trader.gateways.okx.basis_demo import DemoGateway
from quant_trader.strategies.btc_basis import dec


class OKXSpot:
    def __init__(self, asset):
        self.asset = asset
        self.symbol = asset + "-USDT"
        self.g = DemoGateway(None)

    def balances(self):
        rows = self.g.api("account/balance", {"ccy": self.asset+",USDT"})[0]["details"]
        return {r["ccy"]: min(dec(r["cashBal"]), dec(r["availBal"] or 0)) for r in rows}

    def prepare(self):
        rows = self.g.api("account/instruments", {"instType": "SPOT", "instId": self.symbol})
        row = next((r for r in rows if r["instId"] == self.symbol and r["state"] == "live"
                    and r["quoteCcy"] == "USDT" and "USDT" in r["tradeQuoteCcyList"]), None)
        if not row:
            raise ValueError("OKX 模拟账户未挂牌 " + self.symbol)
        cfg = self.g.api("account/config")[0]
        self.mode = "cross" if cfg["acctLv"] in ("3", "4") else "cash"
        grouped = self.g.api("account/trade-fee", {"instType":"SPOT", "groupId":row["groupId"]})
        rate, = [abs(dec(f["taker"])) for f in grouped[0]["feeGroup"] if f["groupId"] == row["groupId"]]
        return dict(account=cfg["uid"], balance=self.balances(), fees=dict(buy=rate, sell=rate),
                    step=dec(row["lotSz"]), minimum=dec(row["minSz"]), min_value=0,
                    tick=dec(row["tickSz"]))

    def book(self):
        return self.g.book(self.symbol)

    def place(self, side, qty, price, cid):
        return self.g.api("trade/order", body=dict(instId=self.symbol, tdMode=self.mode,
                          side=side, ordType="fok", sz=str(qty), px=str(price), clOrdId=cid,
                          tradeQuoteCcy="USDT"))[0]["ordId"]

    def status(self, side, cid, *, include_fills=True):
        row = self.g.api("trade/order", {"instId":self.symbol, "clOrdId":cid})[0]
        if row["clOrdId"] != cid or row["instId"] != self.symbol or row["side"] != side:
            raise ValueError("OKX 回报身份不匹配")
        fills = self.g.api("trade/fills", {"instId":self.symbol, "ordId":row["ordId"]}) if include_fills else []
        return dict(order=row["ordId"], state=row["state"], qty=dec(row["accFillSz"]),
                    terminal=row["state"] in ("filled","canceled","mmp_canceled"),
                    fills=[(f["tradeId"], dec(f["fillSz"]), dec(f["fillPx"])*dec(f["fillSz"]),
                            f["feeCcy"], -dec(f["fee"])) for f in fills])
