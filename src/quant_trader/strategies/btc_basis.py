"""Executable depth and the opportunity cost of a fully funded cash-and-carry."""
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

DAY = 86_400_000


def dec(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal: {value!r}") from exc
    if not result.is_finite():
        raise ValueError("Expected a finite decimal")
    return result


def positive(value):
    value = dec(value)
    if value <= 0:
        raise ValueError("Expected a positive quantity or price")
    return value


def stamp(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="seconds")


def number(value):
    return format(dec(value).normalize(), "f")


def treasury(principal_usd, rate, start, end):
    if end < start:
        raise ValueError("End precedes start")
    return dec(principal_usd) * dec(rate) * (end - start) / (365 * DAY)


def sweep(levels, quantity, multiplier, reverse=False):
    levels = [(positive(p), positive(v) * multiplier) for p, v, *_ in levels]
    remaining, cost, limit = quantity, dec(0), None
    for price, size in sorted(levels, reverse=reverse):
        take = min(size, remaining)
        remaining -= take
        cost += take * price
        limit = price
        if not remaining:
            break
    return sum((v for _, v in levels), dec(0)), cost, limit


def evaluate(plan, spot, future, now):
    """Book sizes are native BTC/contracts; all inputs are persisted by the caller."""
    qty = positive(plan["qty"])
    gross_qty = positive(plan.get("spot_order_qty", qty))
    mult = positive(plan["btc_per_contract"])
    for amount, minimum, step in ((gross_qty, plan["spot_min"], plan["spot_step"]),
                                  (qty / mult, plan["contract_min"], plan["contract_step"])):
        if amount < positive(minimum) or amount % positive(step):
            raise ValueError("Target cannot be hedged on both quantity grids")
    cap = positive(plan["capital"])
    fx = positive(plan["fx"])
    margin, reserve = positive(plan["margin"]), dec(plan["reserve"])
    if reserve < 0 or margin + reserve >= cap:
        raise ValueError("Invalid capital allocation")
    sa, buy, ask = sweep(spot["asks"], gross_qty, dec(1))
    fa, sell, bid = sweep(future["bids"], qty, mult, reverse=True)
    t1, t2 = int(spot["ts"]), int(future["ts"])
    result = dict(spot_btc=sa, future_btc=fa, available_btc=min(sa, fa),
                  spot_ts=t1, future_ts=t2, reason="")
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
        if fees < 0:
            raise ValueError("Expected nonnegative estimated costs")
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
