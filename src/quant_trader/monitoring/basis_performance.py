"""Read-only strategy performance, reconstructed from its own order journal."""
import json
from decimal import Decimal

from quant_trader.execution.basis_ledger import Position


def performance(db, scope, now_ms):
    # A recorded budget establishes the start of this funded strategy period.
    # Do not substitute total account equity or reset the period at watcher restarts.
    first = db.execute("""SELECT start, json_extract(input, '$.plan.budget_usd')
        FROM trades WHERE scope=? AND json_extract(input, '$.plan.budget_usd') IS NOT NULL
        ORDER BY start LIMIT 1""", (scope,)).fetchone()
    if first is None:
        return None
    start, budget = first[0], Decimal(first[1])
    rows = db.execute("""SELECT t.id,t.start,t.input,e.kind,e.ts,e.data
        FROM events e JOIN trades t ON t.id=e.trade
        WHERE t.scope=? AND t.start>=? ORDER BY e.seq""", (scope, start)).fetchall()
    positions, prices = {}, {}
    points = [{"ts": start, "value": str(budget), "gap": False}]
    exposed = False
    pending = set()
    latest_mark = None
    pnl = Decimal(0)
    for trade, opened, raw, kind, ts, data in rows:
        if kind not in ("order", "status", "fill", "mark", "delivery", "liquidation", "close"):
            continue
        if trade not in positions:
            positions[trade] = Position(json.loads(raw)["plan"], opened)
        pos = positions[trade]
        event = json.loads(data)
        pos.apply(kind, event, ts)
        pending.discard(trade)
        if pos.pending:
            pending.add(trade)
        if kind in ("order", "status"):
            continue
        if kind == "fill":
            order = pos.orders[event["oid"]]
            if order["leg"] == "spot":
                prices[pos.plan["spot"]] = Decimal(event["px"])
            else:
                prices[pos.plan["contract"]] = Decimal(event["px"])
        elif kind == "mark":
            prices[pos.plan["spot"]] = Decimal(event["spot_px"])
            prices[pos.plan["contract"]] = Decimal(event["px"])
            latest_mark = ts
        pnl = Decimal(0)
        for item in positions.values():
            if item.close:
                pnl += item.close["net_usd"]
                continue
            net = item.spot_flow + item.future_pnl - item.fees
            if item.spot:
                net += item.spot * prices[item.plan["spot"]]
            if item.short:
                net += item.short_cost - item.short * prices[item.plan["contract"]]
            # No historical live FX series exists; use each recorded entry FX.
            pnl += net * Decimal(item.plan["fx"])
        ts = max(ts, points[-1]["ts"])
        points.append({"ts": ts, "value": str(budget + pnl),
                       "gap": exposed and ts - points[-1]["ts"] > 3 * 3600_000})
        exposed = any(p.spot or p.short for p in positions.values())
    # Flat, uninvested cash is known between events; held positions need fresh marks.
    if not exposed and now_ms > points[-1]["ts"]:
        points.append({"ts": now_ms, "value": str(budget + pnl), "gap": False})
    stale = exposed and (latest_mark is None or now_ms - latest_mark > 180_000)
    return dict(start=start, budget=str(budget), pnl=str(pnl), points=points,
                asof=points[-1]["ts"], stale=stale, pending=bool(pending))
