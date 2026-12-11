"""Fill-history backfill outside the trading path and its network critical section."""
import fcntl
import json

from quant_trader.execution import cross_spot as spot, cross_orders


def backfill(directory=None):
    directory = spot.DIRECTORY if directory is None else directory
    updated, failed = 0, 0
    for path in sorted(directory.glob("*.json")):
        original = json.loads(path.read_text())
        if not original.get("accounting_pending") or not original.get("orders"):
            continue
        if not all(row is not None and spot.confirmed(row) for _, _, row in cross_orders.entries(original)):
            continue
        fills, error = {}, None
        try:
            venues = spot.adapters(original["asset"])
            spot.verify_accounts(original, venues)
            for key, side, row in cross_orders.entries(original):
                if spot.fills_complete(row):
                    continue
                result = venues[original["plan"][side]].fills(side, row["order"])
                if not spot.fills_complete(dict(row, fills=result)):
                    raise ValueError("成交明细未齐或存在重复编号")
                fills[key] = result
        except Exception as exc:
            # Do not persist signed URLs or credentials from SDK exceptions.
            error = type(exc).__name__
            failed += 1
        with (directory / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue  # Retry next sweep; never hold the execution lock for I/O.
            latest = json.loads(path.read_text())
            if latest["orders"] != original["orders"] or latest["attempted"] != original["attempted"] or latest.get("recoveries") != original.get("recoveries"):
                continue
            for key, side, row in cross_orders.entries(latest):
                if key in fills:
                    row["fills"] = fills[key]
            previous_state = latest["state"]
            spot.settle(latest)
            if previous_state == "paired" and latest["state"] == "attention":
                latest["attention_reason"] = "residual_after_accounting"
            if error:
                latest["accounting_error"] = error
            else:
                latest.pop("accounting_error", None)
            spot.write(path, latest)
            updated += 1
    return {"updated":updated, "failed":failed}
