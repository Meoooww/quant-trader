"""Price equal quantities against both spot books, with fees in quote equivalent."""
from quant_trader.market import sweep
from quant_trader.validation import dec, positive


def evaluate(books, fees, qty, rebalance):
    qty = positive(qty)
    if dec(rebalance) < 0:
        raise ValueError("调资费用不能为负")
    plans = []
    for buy, sell in (("binance", "okx"), ("okx", "binance")):
        asks, cost, ceiling = sweep(books[buy]["asks"], qty, 1)
        bids, proceeds, floor = sweep(books[sell]["bids"], qty, 1, reverse=True)
        if min(asks, bids) < qty:
            continue
        buy_fee, sell_fee = fees[buy]["buy"], fees[sell]["sell"]
        fee = cost * buy_fee + proceeds * sell_fee
        plans.append(dict(buy=buy, sell=sell, qty=qty, buy_limit=ceiling, sell_limit=floor,
                          buy_avg=cost/qty, sell_avg=proceeds/qty, gross=proceeds-cost,
                          fees=fee, rebalance=rebalance, net=proceeds-cost-fee-rebalance,
                          limit_net=qty*(floor*(1-sell_fee)-ceiling*(1+buy_fee))-rebalance))
    return plans


def paper_fills(plan, rates, asset):
    """Independent scenarios with enough USDT and base inventory at each venue."""
    qty = plan["qty"]
    buy, sell = plan["buy"], plan["sell"]
    cost, proceeds = qty * plan["buy_avg"], qty * plan["sell_avg"]
    # Paper model charges both fees in quote currency. Venue reports govern demo.
    return {buy: {asset: qty, "USDT": -cost * (1 + rates[buy]["buy"])},
            sell: {asset: -qty, "USDT": proceeds * (1 - rates[sell]["sell"])}}
