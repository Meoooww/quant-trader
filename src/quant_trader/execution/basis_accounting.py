"""Attribute shared-account BTC changes using cross-strategy orders and OKX bills."""
import json

from quant_trader.execution.cross_orders import entries
from quant_trader.runtime_paths import PATHS
from quant_trader.strategies.btc_basis import dec


def cross_spot_changes(gateway, uid, start, end):
    known = {}
    for path in PATHS.cross_journal("demo").glob("*.json"):
        record = json.loads(path.read_text())
        if record.get("asset") != "BTC" or str(record.get("accounts", {}).get("okx")) != uid:
            continue
        for reference, side, order in entries(record):
            if record["plan"][side] == "okx" and order and order.get("order"):
                oid = str(order["order"])
                owner = dict(strategy="cross-spot", environment="demo", account=uid,
                             trade=record.get("id", path.stem), side=side,
                             source="recovery" if isinstance(reference, int) else "original")
                if oid in known:
                    raise ValueError("跨平台订单重复归属，无法确认账户账单")
                known[oid] = owner
    if not known:
        return dec(0), []
    bills, cursors = {}, set()
    params = dict(ccy="BTC", instType="SPOT", type="2", begin=str(start), end=str(end), limit="100")
    while True:
        page = gateway.api("account/bills-archive", params.copy())
        for row in page:
            if (row.get("ordId") in known and row.get("ccy") == "BTC"
                    and row.get("instType") == "SPOT" and row.get("type") == "2"
                    and row.get("instId") == "BTC-USDT" and start < int(row["ts"]) <= end):
                # balChg already includes any BTC fee. One bill is counted once.
                bill = {k: row[k] for k in ("billId", "ordId", "ts", "balChg")}
                bill.update(known[row["ordId"]])
                if row["billId"] in bills and bills[row["billId"]] != bill:
                    raise ValueError("同一账户账单内容冲突")
                bills[row["billId"]] = bill
        if len(page) < 100:
            break
        cursor = page[-1]["billId"]
        if cursor in cursors:
            raise ValueError("OKX 账户账单分页未前进")
        cursors.add(cursor)
        params["after"] = cursor
    return sum((dec(row["balChg"]) for row in bills.values()), dec(0)), list(bills.values())
