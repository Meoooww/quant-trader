"""Binance Spot Demo Trading adapter for a paired FOK order."""
from quant_trader.gateways.binance.account import client, payload
from quant_trader.gateways.binance.spot import read_depth
from quant_trader.strategies.btc_basis import dec


class BinanceSpot:
    def __init__(self, asset):
        self.asset = asset
        self.symbol = asset + "USDT"
        self.api = client("demo")

    def account_id(self):
        return str(payload(self.api.get_account())["uid"])

    def balances(self, account=None):
        account = account or payload(self.api.get_account())
        return {r["asset"]:dec(r["free"]) for r in account["balances"] if r["asset"] in (self.asset,"USDT")}

    def prepare(self):
        account = payload(self.api.get_account())
        row, = payload(self.api.exchange_info(symbol=self.symbol))["symbols"]
        if not account["canTrade"] or row["status"] != "TRADING" or "LIMIT" not in row["orderTypes"]:
            raise ValueError("币安模拟账户或品种不可交易")
        filters = {r["filterType"]:r for r in row["filters"]}
        commissions = payload(self.api.account_commission(symbol=self.symbol))
        groups = [commissions[k] for k in ("standardCommission","specialCommission","taxCommission")]
        rates = {s:sum(dec(g["taker"])+dec(g[extra]) for g in groups)
                 for s, extra in (("buy","buyer"), ("sell","seller"))}
        return dict(account=str(account["uid"]), balance=self.balances(account), fees=rates,
                    step=dec(filters["LOT_SIZE"]["stepSize"]), minimum=dec(filters["LOT_SIZE"]["minQty"]),
                    min_value=dec((filters.get("NOTIONAL") or filters["MIN_NOTIONAL"])["minNotional"]),
                    tick=dec(filters["PRICE_FILTER"]["tickSize"]))

    def book(self):
        return read_depth(self.symbol, self.api)

    def place(self, side, qty, price, cid):
        return payload(self.api.new_order(symbol=self.symbol, side=side.upper(), type="LIMIT",
                       time_in_force="FOK", price=str(price), quantity=str(qty), new_client_order_id=cid))["orderId"]

    def status(self, side, cid, *, include_fills=True):
        row = payload(self.api.get_order(symbol=self.symbol, orig_client_order_id=cid))
        if row["clientOrderId"] != cid or row["symbol"] != self.symbol or row["side"] != side.upper():
            raise ValueError("币安回报身份不匹配")
        return dict(order=row["orderId"], state=row["status"], qty=dec(row["executedQty"]),
                    quote=dec(row["cummulativeQuoteQty"]),
                    terminal=row["status"] in ("FILLED","EXPIRED","CANCELED","REJECTED","EXPIRED_IN_MATCH"),
                    fills=self.fills(side, row["orderId"]) if include_fills else [])

    def fills(self, side, order_id):
        rows = payload(self.api.my_trades(symbol=self.symbol, order_id=order_id, limit=1000))
        if any(str(f["orderId"]) != str(order_id) or f["symbol"] != self.symbol
               or f["isBuyer"] != (side == "buy") for f in rows):
            raise ValueError("币安成交明细身份不匹配")
        return [(f["id"], dec(f["qty"]), dec(f["quoteQty"]), f["commissionAsset"],
                 dec(f["commission"])) for f in rows]
