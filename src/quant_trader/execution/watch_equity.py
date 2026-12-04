"""OKX USD trading-account equity history for a single monitoring run."""
import json
import sqlite3
from datetime import datetime

from quant_trader.execution.okx_demo import ledger_for
from quant_trader.gateways.okx.basis_demo import DemoGateway
from quant_trader.notifications.config import ROOT
from quant_trader.strategies.btc_basis import dec


def snapshot(gateway, ledger, run_end):
    row = gateway.api("account/balance")[0]
    total = dec(row["totalEq"])
    ts = int(row["uTime"])
    coins = [{k:v.get(k) for k in ("ccy","cashBal","availBal","eq","eqUsd","liab","upl")}
             for v in row["details"] if dec(v.get("eq") or 0) or dec(v.get("liab") or 0)]
    with ledger.connection() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS account_equity
            (run_end INTEGER, ts INTEGER, usd TEXT NOT NULL, coins TEXT NOT NULL,
             PRIMARY KEY(run_end,ts))""")
        db.execute("INSERT OR IGNORE INTO account_equity VALUES(?,?,?,?)",
                   (run_end, ts, str(total), json.dumps(coins)))
        first = db.execute("SELECT * FROM account_equity WHERE run_end=? ORDER BY ts LIMIT 1",
                           (run_end,)).fetchone()
        counts = db.execute("SELECT COUNT(*) FROM events WHERE kind='fill' AND ts>=?", (first['ts'],)).fetchone()[0]
    return dict(asof=datetime.fromtimestamp(ts/1000).astimezone().isoformat(timespec="seconds"),
                usd=str(total), initial_usd=first["usd"], initial_ts=first["ts"],delta=str(total-dec(first["usd"])),
                coins=coins,strategy_fills=counts)


if __name__=="__main__":
    gateway = DemoGateway(None)
    state = json.loads((ROOT/"var/btc-basis/watch/status.json").read_text())
    uid = gateway.api("account/config")[0]["uid"]
    if uid != state["uid"]:
        raise ValueError("当前模拟账户与盯盘账户不一致")
    print(json.dumps(snapshot(gateway,ledger_for(uid),state["until"]),ensure_ascii=False,indent=2))
