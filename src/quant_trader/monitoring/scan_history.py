"""Rolling seven-day decision samples and independent, durable daily counters."""
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import json
import sqlite3

from quant_trader.runtime_paths import PATHS


def database(asset):
    return PATHS.scans({"BTC":"demo","PAXG":"paper"}[asset])


def record(path, asset, qty, result, evidence=None):
    when = datetime.fromisoformat(result["at"])
    day = when.astimezone().date().isoformat()
    ts = int(when.timestamp()*1000)
    plans = result.get("plans", [])
    profitable = [p for p in plans if Decimal(str(p["limit_net"])) > 0]
    inventory = ("卖方现货库存不足","买方 USDT 不足","纸上库存不足")
    missed = (profitable and all(any(reason in inventory for reason in p.get("blocked",[])) for p in profitable))
    best = max((float(p["limit_net"]) for p in plans), default=None)
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=1)) as db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS scans(ts INTEGER, asset TEXT, qty TEXT, action TEXT,
              directions TEXT, reason TEXT, trade_id TEXT, evidence TEXT, PRIMARY KEY(ts,asset));
          CREATE TABLE IF NOT EXISTS daily(day TEXT, asset TEXT, first_ts INTEGER, samples INTEGER,
              positive INTEGER, inventory_missed INTEGER, fills INTEGER, errors INTEGER, best REAL,
              PRIMARY KEY(day,asset));
          CREATE TABLE IF NOT EXISTS counted_fills(asset TEXT, id TEXT, PRIMARY KEY(asset,id));
        """)
        with db:
            ins = db.execute("INSERT OR IGNORE INTO scans VALUES(?,?,?,?,?,?,?,?)",
                             (ts,asset,str(qty),result["action"],json.dumps(plans,default=str,ensure_ascii=False),
                              result.get("error") or ("五档深度不足" if result["action"]=="scan" and not plans else result.get("state")),
                              result.get("id"),json.dumps(evidence,default=str,ensure_ascii=False) if evidence else None))
            if not ins.rowcount:
                return
            filled = 0
            if result.get("id") and (result.get("state")=="paired" or result["action"]=="paper_fill"):
                filled = db.execute("INSERT OR IGNORE INTO counted_fills VALUES(?,?)",(asset,str(result["id"]))).rowcount
            db.execute("""INSERT INTO daily VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(day,asset) DO UPDATE SET samples=samples+excluded.samples,
                  positive=positive+excluded.positive, inventory_missed=inventory_missed+excluded.inventory_missed,
                  fills=fills+excluded.fills,errors=errors+excluded.errors,
                  best=CASE WHEN best IS NULL OR excluded.best>best THEN excluded.best ELSE best END""",
                (day,asset,ts,1,int(bool(profitable)),int(bool(missed)),filled,int(result["action"]=="error" or bool(result.get("error"))),best))
            db.execute("DELETE FROM scans WHERE ts<?",(int((when-timedelta(days=7)).timestamp()*1000),))


def today(path, asset):
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='daily'").fetchone():
            return None
        return db.execute("SELECT first_ts,samples,positive,inventory_missed,fills,errors,best FROM daily WHERE day=? AND asset=?",
                          (datetime.now().astimezone().date().isoformat(),asset)).fetchone()
