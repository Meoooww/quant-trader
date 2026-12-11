"""Size OKX demo orders from spendable cash, depth and instrument quantity grids."""
from decimal import ROUND_CEILING
from fractions import Fraction
from math import lcm, gcd

from quant_trader.strategies.btc_basis import dec, number, positive, sweep


def common_step(a, b):
    a, b = Fraction(a), Fraction(b)
    return Fraction(lcm(a.numerator, b.numerator), gcd(a.denominator, b.denominator))


def size_pair(plan, spot, future, available, fee_type):
    mult = positive(plan["btc_per_contract"])
    step = positive(plan["spot_step"])
    rate = dec(plan["spot_rate"])
    retained = 1 - rate if fee_type == "0" else dec(1)
    if not 0 < retained <= 1:
        raise ValueError("现货手续费率无效")
    net_step = common_step(step, mult * positive(plan["contract_step"]))
    net_unit = dec(net_step.numerator) / dec(net_step.denominator)
    def gross_for(net):
        return (net / retained / step).to_integral_value(rounding=ROUND_CEILING) * step
    first = max(1, -(-Fraction(positive(plan["spot_min"])) // Fraction(net_unit)),
                -(-Fraction(mult * positive(plan["contract_min"])) // Fraction(net_unit)))
    def terms(n):
        net = net_unit * n
        gross = gross_for(net)
        _, _, ask = sweep(spot["asks"], gross, dec(1))
        notional = gross * ask  # reserve for the entire FOK at its limit price
        margin = net * max(positive(p) for p, *_ in future["bids"]) / positive(plan["leverage"])
        reserve = (notional + margin) / 10
        capital = notional + (notional * rate if fee_type == "1" else 0) + margin + reserve
        return dict(expected_net=number(gross * retained), qty=number(net), spot_order_qty=number(gross), margin=number(margin),
                    reserve=number(reserve), capital=number(capital))

    avail = max(dec(0), dec(available))
    def volume(levels):
        return sum((positive(v) for _, v, *_ in levels), dec(0))
    high = int(min(volume(spot["asks"])*retained/net_unit, volume(spot.get("bids",[]))/net_unit,
                   volume(future["bids"])*mult/net_unit,
                   avail*retained/(net_unit*min(positive(p) for p,*_ in spot["asks"]))))
    low = 0
    while low < high:
        mid = (low + high + 1) // 2
        candidate = terms(mid)
        if dec(candidate["capital"]) <= avail and dec(candidate["spot_order_qty"]) <= volume(spot["asks"]):
            low = mid
        else:
            high = mid - 1
    result = terms(max(first, low))
    if fee_type not in ("0", "1"):
        reason = "无法确认现货手续费币种"
    elif low < first:
        reason = (f"预算下首档需买 {result['spot_order_qty']} BTC，"
                  f"需资金 {result['capital']} USDC，可用 {number(avail)} USDC"
                  if dec(result["capital"]) > avail else "三侧盘口深度不足以完成一组可配对数量")
    else:
        reason = ""
    return dict(result, sizing="cash-depth", fee_type=fee_type, entry_block=reason)
