"""Spot-first execution and strictly residual-only recovery for the OKX demo."""
from decimal import ROUND_DOWN

from quant_trader.execution.basis_ledger import client_id
from quant_trader.gateways.okx.basis_demo import DemoError, now_ms
from quant_trader.market import sweep
from quant_trader.strategies.btc_basis import treasury
from quant_trader.validation import dec, number, positive

ENTRY_MS = 5000
ESCALATION_MS = 15000


def on_grid(qty, minimum, step):
    return qty >= positive(minimum) and qty % positive(step) == 0


def submit(gateway, ledger, trade, oid, leg, side, qty, px, order_type):
    # The claim is committed before I/O. An ambiguous submission is only looked up.
    if not ledger.record(trade, "dispatch:" + oid, "reconcile", now_ms(),
                         oid=oid, order_type=order_type, price=number(px) if px else None):
        return
    plan = ledger.state(trade).plan
    inst = plan["spot" if leg == "spot" else "contract"]
    try:
        reply = gateway.order(inst, side, number(qty), px, oid, order_type=order_type)
    except Exception as exc:
        refused = isinstance(exc, DemoError) and exc.code in {"51000", "51008", "51010", "51121"}
        ledger.record(trade, "submit:" + oid, "status", now_ms(), oid=oid,
                      status="rejected" if refused else "unknown", reason=str(exc) if isinstance(exc, DemoError) else type(exc).__name__)
    else:
        ledger.record(trade, "ack:" + oid, "reconcile", now_ms(), oid=oid, exchange_order_id=reply["ordId"])


def fresh(book, plan):
    return 0 <= now_ms() - int(book["ts"]) <= plan["max_age_ms"]


def opening_hedge(gateway, state, deadline):
    """Check the first spot fill against the hedge limit price and Treasury return."""
    p, hedge = state.plan, state.exposure
    mult = positive(p["btc_per_contract"])
    unit = mult * positive(p["contract_step"])
    target = (hedge / unit).to_integral_value(rounding=ROUND_DOWN) * unit
    if p.get("residual_price_usd"):
        tail = (hedge - target) * positive(p["residual_price_usd"])
        if tail < dec(p["residual_tolerance_usd"]):
            hedge = target
    qty = hedge / mult
    if not on_grid(qty, p["contract_min"], p["contract_step"]):
        return None
    book = gateway.book(p["contract"])
    depth, _, bid = sweep(book["bids"], hedge, mult, reverse=True)
    if not fresh(book, p) or depth < hedge:
        return None

    sale = bid * hedge
    costs = (state.fees + abs(state.spot_flow) * dec(p["spot_rate"]) +
             sale * (dec(p["future_rate"]) + dec(p["delivery_rate"])))
    net = (sale + state.spot_flow - costs) * dec(p["fx"])
    bond = treasury(dec(p["capital"]) * dec(p["fx"]), p["rate"], state.start, p["expiry"])
    if net > bond and now_ms() < deadline:
        return "future", "sell", qty, bid, "ioc", "hedge"
    return None


def next_action(gateway, state, deadline):
    """Called only with reconciled inventory, terminal originals and no live orders."""
    p, delta = state.plan, state.exposure
    if not delta:
        return None, ""
    spot_long = delta > 0
    if spot_long and p.get("execution") == "spot-first" and len(state.orders) == 1:
        cutoff = min(deadline, p["expiry"])
        if now_ms() < cutoff and (hedge := opening_hedge(gateway, state, cutoff)):
            return hedge, "按现货净成交量对冲"

    leg, side = ("spot", "sell") if spot_long else ("future", "buy")
    unit = dec(1) if spot_long else positive(p["btc_per_contract"])
    prefix = "spot" if spot_long else "contract"
    step = positive(p[prefix + "_step"])
    qty = (abs(delta) / unit / step).to_integral_value(rounding=ROUND_DOWN) * step
    if qty < positive(p[prefix + "_min"]):
        return None, "剩余敞口低于最小可交易量"
    book = gateway.book(p[prefix])
    if (not fresh(book, p) or not book.get("asks") or not book.get("bids") or
            positive(book["bids"][0][0]) > positive(book["asks"][0][0])):
        return None, "等待有效退出盘口"
    exits = [o for o in state.orders.values() if o.get("source") == "recovery"]
    if exits and now_ms() - exits[-1]["created"] < 15000 and exits[-1]["order_type"] == "market":
        return None, "上次市价退出未清完，限频后重试"
    levels = book["bids" if spot_long else "asks"]
    _, _, px = sweep(levels, qty * unit, unit, reverse=spot_long)
    return (leg, side, qty, px, "market" if exits else "ioc", "recovery"), "退出未对冲余量"


def act(gateway, ledger, trade, state, action, reason):
    leg, side, qty, px, order_type, source = action
    oid = client_id(trade, f"{source}/{len(state.orders)}")
    ledger.record(trade, "order:" + oid, "order", now_ms(), oid=oid, leg=leg, side=side,
                  qty=number(qty), source=source, order_type=order_type, reference_px=number(px), reason=reason, created=now_ms())
    submit(gateway, ledger, trade, oid, leg, side, qty, px, order_type)
