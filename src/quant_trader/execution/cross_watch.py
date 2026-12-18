"""Autonomous demo spot watcher. All exchange writes use the existing paired executor."""
from argparse import Namespace
from quant_trader.storage import database, locked, read_json, write_json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json, time
from quant_trader.monitoring.runtime_log import stop_event

from quant_trader.execution import cross_orders, cross_spot as spot
from quant_trader.execution.cross_accounting import backfill
from quant_trader.execution.cross_recovery import safe_error, blocked
from quant_trader.notifications.cross_spot import CrossNotifications
from quant_trader.monitoring import scan_history
from quant_trader.validation import dec

from quant_trader.monitoring.watch_memory import WatchMemory
from quant_trader.runtime_paths import PATHS

WATCH = PATHS.cross_watch
INTERVAL = 30
BTC_QTY, PAXG_QTY = dec("0.00012"), dec("0.002")
REBALANCE = dec("0")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def btc_scan():
    with locked(spot.DIRECTORY / "lock"):
        if previous := cross_orders.pending(spot.DIRECTORY):
            tid = previous["id"]
            try:
                automatic = previous.get("mode") == "open" and previous.get("source") == "watch"
                result = spot.dispatch(Namespace(action="recover" if automatic else "sync", id=tid, automatic=automatic))
                return {"action":"reconcile", "id":tid, "state":result["state"],
                        "gross_unhedged":result.get("gross_unhedged"),
                        "reason":result.get("recovery_block"), "error":result.get("recovery_block")}
            except Exception as exc:
                path = spot.DIRECTORY / (tid+".json")
                current, error = read_json(path), error_text(exc)
                blocked(current, path, "reconcile_error_"+safe_error(exc).replace(" ", "_"), "订单核对失败："+error+"；结果未知时不重复提交")
                return {"action":"reconcile", "id":tid, "state":"attention", "error":current["recovery_block"]}
        result = spot.dispatch(Namespace(action="open", asset="BTC", qty=BTC_QTY,
                                         rebalance_usdt=REBALANCE, source="watch"))
        if "id" in result:
            return {"action":"order", "id":result["id"], "state":result["state"], "plans":result["directions"],
                    "net_usdt":result.get("net_usdt_at_buy_price")}
        return {"action":"scan", "_evidence":result.get("_evidence"), "plans":[{key:p[key] for key in ("buy","sell","limit_net","blocked")}
                                          for p in result["plans"]]}


def paper_trade(db, snapshot):
    db.execute("CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY, ts TEXT, okx TEXT UNIQUE, "
               "binance TEXT UNIQUE, wallet TEXT NOT NULL, snapshot TEXT NOT NULL)")
    last = db.execute("SELECT wallet FROM trades ORDER BY id DESC LIMIT 1").fetchone()
    wallet = (json.loads(last[0]) if last else {venue:{"USDT":"100","PAXG":"0.02"} for venue in spot.VENUES})
    books = snapshot["books"]
    ids = (str(books["okx"]["seqId"]), str(books["binance"]["last_update_id"]))
    best = sorted(snapshot["plans"], key=lambda p:p["limit_net"], reverse=True)
    directions, eligible = [], None
    for p in best:
        why = ["限价计入费用后收益不足"] if p["limit_net"] <= 0 else []
        after = {v: {c: dec(wallet[v][c]) + n for c, n in d.items()} for v, d in p["delta"].items()}
        if any(n < 0 for balances in after.values() for n in balances.values()):
            why.append("纸上库存不足")
        if not why and eligible is None: eligible = p, after
        directions.append(dict(buy=p["buy"],sell=p["sell"],limit_net=p["limit_net"],blocked=why))
    summary = {"action":"scan", "plans":directions, "best_net_usdt":best[0]["limit_net"] if best else None}
    if any(p["limit_net"] > 0 and p["blocked"] for p in directions):
        summary["_evidence"] = dict(books=books,rates=snapshot["rates"],wallet=wallet)
    if eligible:
        plan, after = eligible
        snapshot["buy"] = plan["buy"]
        with db:
            inserted = db.execute("INSERT OR IGNORE INTO trades (ts,okx,binance,wallet,snapshot) VALUES (?,?,?,?,?)",
                                  (now(),*ids,json.dumps(after,default=str),json.dumps(snapshot,default=str)))
        return {**summary,"action":"paper_fill" if inserted.rowcount else "same_book",
                "id":inserted.lastrowid if inserted.rowcount else None,
                "buy":plan["buy"],"net_usdt":plan["net"]}
    return summary


def error_text(exc):
    # Network errors can include signed URLs. Expose only locally defined gate messages.
    if type(exc) is ValueError and str(exc).startswith(("盘口", "先核对交易", "委托或回报需核对", "原卖出限价")):
        return str(exc)
    return safe_error(exc)


def run():
    WATCH.mkdir(parents=True,exist_ok=True)
    status = WATCH / "status.json"
    stop = stop_event()
    spot.DIRECTORY.mkdir(parents=True,exist_ok=True)
    PATHS.paper_wallet.parent.mkdir(parents=True,exist_ok=True)
    with locked(WATCH / "lock"), database(PATHS.paper_wallet) as db, ThreadPoolExecutor(max_workers=1) as accounting:
        state = read_json(status, {"cycles": 0})
        state.update(started=now(),mode="running",interval_seconds=INTERVAL)
        memory = WatchMemory("cross-watch")
        memory.record("start", state)
        notifications = accounting_job = None
        while not stop.is_set():
            start = time.monotonic()
            if accounting_job is None or accounting_job.done():
                if accounting_job is not None:
                    try:
                        state["accounting"] = accounting_job.result()
                    except Exception as exc:
                        state["accounting"] = {"error":error_text(exc)}
                accounting_job = accounting.submit(backfill)
            for name, scan in (("BTC",btc_scan),("PAXG",lambda:paper_trade(db,spot.public_paper("PAXG",PAXG_QTY,REBALANCE)))):
                try:
                    state[name] = {**scan(),"at":now()}
                except Exception as exc:
                    state[name] = {"action":"error","error":error_text(exc),"at":now()}
                evidence = state[name].pop("_evidence", None)
                try:
                    scan_history.record(scan_history.database(name),name,BTC_QTY if name=="BTC" else PAXG_QTY,
                                        state[name],evidence)
                except Exception as exc:
                    state[name]["history_error"] = type(exc).__name__
            state.update(cycles=state["cycles"]+1,heartbeat=now())
            try:
                if notifications is None:
                    notifications = CrossNotifications(spot.DIRECTORY)
                notifications.collect(db)
                state["notifications"] = "configured"
            except Exception as exc:
                state["notifications"] = error_text(exc)
            write_json(status,state)
            memory.record("sample", state)
            stop.wait(max(1, INTERVAL-(time.monotonic()-start)))
        state.update(mode="stopped",heartbeat=now())
        memory.record("exit", state)
        write_json(status,state)
        if notifications is not None:
            notifications.service.close()


if __name__ == "__main__":
    run()
