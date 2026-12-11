"""Original legs and durable recovery attempts in one trade journal.

A recovery never replaces the original order or reuses its client order ID.
All consumers count each exchange order exactly once.
"""


def entries(record):
    seen = set()
    orders = [(side, side, record.get("orders", {}).get(side)) for side in record.get("attempted", [])]
    orders.extend((index, attempt["side"], attempt.get("order"))
                  for index, attempt in enumerate(record.get("recoveries", [])))
    for reference, side, row in orders:
        key = (record["plan"][side], str(row["order"])) if row and row.get("order") else None
        if key is not None:
            if key in seen:
                raise ValueError("重复交易所订单编号")
            seen.add(key)
        yield reference, side, row


def client_id(record, key):
    return record["recoveries"][key]["client_order_id"] if isinstance(key, int) else record["id"] + key


def put(record, key, row):
    if isinstance(key, int):
        record["recoveries"][key]["order"] = row
    else:
        record["orders"][key] = row
