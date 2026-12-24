"""Original legs and durable recovery attempts in one trade journal.

A recovery never replaces the original order or reuses its client order ID.
All consumers count each exchange order exactly once.
"""

from quant_trader.validation import dec, reject_if
from quant_trader.storage import read_json


def entries(record):
    seen = set()
    orders = [(side, side, record.get("orders", {}).get(side)) for side in record.get("attempted", [])]
    orders.extend((index, attempt["side"], attempt.get("order"))
                  for index, attempt in enumerate(record.get("recoveries", [])))
    for reference, side, row in orders:
        key = (record["plan"][side], str(row["order"])) if row and row.get("order") else None
        if key is not None:
            reject_if(key in seen, "重复交易所订单编号")
            seen.add(key)
        yield reference, side, row


def client_id(record, key):
    return record["recoveries"][key]["client_order_id"] if isinstance(key, int) else record["id"] + key


def put(record, key, row):
    if isinstance(key, int):
        record["recoveries"][key]["order"] = row
    else:
        record["orders"][key] = row


def movements(asset, side, fills):
    """Native-currency cash flows; execution and historical P&L share this rule."""
    delta, seen = {asset: dec(0), "USDT": dec(0)}, set()
    sign = 1 if side == "buy" else -1
    for identity, qty, amount, currency, fee in fills:
        reject_if(str(identity) in seen, "重复成交编号，需核对")
        seen.add(str(identity))
        delta[asset] += sign * dec(qty)
        delta["USDT"] -= sign * dec(amount)
        delta[currency] = delta.get(currency, dec(0)) - dec(fee)
    return delta


def journal(directory):
    for path in sorted(directory.glob("*.json")):
        yield path, read_json(path)


def pending(directory):
    return next((r for _, r in journal(directory) if r.get("state") == "attention"), None)


def paper_plan(trade):
    return next(plan for plan in trade["plans"] if plan["buy"] == trade["buy"])
