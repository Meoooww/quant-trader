"""Executable depth and the opportunity cost of a fully funded cash-and-carry."""
from decimal import Decimal

from quant_trader.market import DAY_MS as DAY, sweep
from quant_trader.validation import dec, number, positive, reject_if


def treasury(principal_usd, rate, start, end):
    reject_if(end < start, "End precedes start")
    return dec(principal_usd) * dec(rate) * (end - start) / (365 * DAY)


def evaluate(plan, spot, future, now):
    """Book sizes are native BTC/contracts; all inputs are persisted by the caller."""
    qty = positive(plan["qty"])
    gross_qty, mult = positive(plan.get("spot_order_qty", qty)), positive(plan["btc_per_contract"])
    for amount, minimum, step in ((gross_qty, plan["spot_min"], plan["spot_step"]),
                                  (qty / mult, plan["contract_min"], plan["contract_step"])):
        reject_if(amount < positive(minimum) or amount % positive(step), "Target cannot be hedged on both quantity grids")
    cap, fx = positive(plan["capital"]), positive(plan["fx"])
    margin, reserve = positive(plan["margin"]), dec(plan["reserve"])
    reject_if(reserve < 0 or margin + reserve >= cap, "Invalid capital allocation")
    sa, buy, ask = sweep(spot["asks"], gross_qty, dec(1))
    fa, sell, bid = sweep(future["bids"], qty, mult, reverse=True)
    t1, t2 = int(spot["ts"]), int(future["ts"])
    result = dict(spot_btc=sa, future_btc=fa, available_btc=min(sa, fa), spot_ts=t1, future_ts=t2, reason="")
    if (min(t1, t2) <= 0 or max(t1, t2) > now or
            now - min(t1, t2) > plan["max_age_ms"] or abs(t1-t2) > plan["max_skew_ms"]):
        result["reason"] = "盘口时间不合规"
    elif sa < gross_qty or fa < qty:
        result["reason"] = "盘口深度不足"
    elif now >= plan["expiry"]:
        result["reason"] = "合约已到期"
    else:
        bond = treasury(cap * fx, plan["rate"], now, plan["expiry"])
        spot_fee_factor = 1 if plan.get("fee_type") == "0" else 2
        fees = dec(plan["cost"]) if "cost" in plan else (
            buy * dec(plan["spot_rate"]) * spot_fee_factor + sell * (dec(plan["future_rate"]) + dec(plan["delivery_rate"])))
        reject_if(fees < 0, "Expected nonnegative estimated costs")
        net = (sell - buy - fees) * fx
        result.update(spot_avg=buy/gross_qty, future_avg=sell/qty, ask_limit=ask, bid_limit=bid,
                      gross_usd=(sell-buy)*fx, fees=fees, net_usd=net, bond_usd=bond, edge_usd=net-bond)
        if buy + margin + reserve > cap:
            result["reason"] = "预算不足"
        elif net <= bond:
            result["reason"] = "未超过短债收益"
    if "available_cash" in plan and dec(plan["available_cash"]) < cap:
        cash_reason = f"模拟账户可用 {plan['available_cash']} {plan['currency']}，预算需要 {number(cap)}"
        result["reason"] = "；".join(filter(None, (result["reason"], cash_reason)))
    return {k: number(v) if isinstance(v, Decimal) else v for k, v in result.items()}
