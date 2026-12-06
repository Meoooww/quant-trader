"""Publish cross-venue journal events to the same Pushover channel as the basis watcher."""
from dataclasses import replace
from decimal import Decimal
import json
import sqlite3
import time

from .config import build_service, load_settings
from .models import Notification
from quant_trader.runtime_paths import PATHS


def btc_notice(record, retro=False):
    state = record["state"]
    if state not in ("paired", "attention"):
        return None
    plan = record["plan"]
    mode = "演练" if record["mode"] == "drill" else "模拟盘"
    title = f"BTC 跨平台{mode} · " + ("双腿成交" if state == "paired" else "待核对")
    if retro:
        title = "历史补发 · " + title
    venue = {"okx":"OKX", "binance":"币安"}
    body = f'{venue[plan["buy"]]} 买 / {venue[plan["sell"]]} 卖，目标 {plan["qty"]} BTC'
    if state == "paired":
        body += f'\n已配平，净损益 {Decimal(record["net_usdt_at_buy_price"]):+.6f} USDT'
    else:
        body += "\n暂停新开仓，需核对订单及敞口"
    return Notification.create(["cross-spot", record["id"], state],title,body+"\n交易 "+record["id"],
                               priority=int(state == "attention"))


class CrossNotifications:
    def __init__(self, directory):
        settings = load_settings()
        if not settings:
            raise ValueError("Pushover 未启用")
        self.directory = directory
        self.service = build_service(replace(settings,database=PATHS.notices("cross-watch")))
        self.service.start()

    def publish(self, notice):
        if self.service.publish(notice):
            return True
        return bool(self.service.store.rows(notice.event_id))

    def collect(self, db):
        # Persist publication markers past the sender's normal 14-day retention.
        db.execute("CREATE TABLE IF NOT EXISTS notified (key TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS notify_cursor (paper_id INTEGER, activated REAL)")
        with db:
            db.execute("INSERT INTO notify_cursor SELECT 0,? WHERE NOT EXISTS (SELECT 1 FROM notify_cursor)",
                       (time.time(),))
        paper_id, activated = db.execute("SELECT paper_id, activated FROM notify_cursor").fetchone()
        for path in sorted(self.directory.glob("*.json")):
            # Avoid rereading already settled journals every scan.
            if db.execute("SELECT 1 FROM notified WHERE key=?", (path.stem+"/paired",)).fetchone():
                continue
            record = json.loads(path.read_text())
            if record.get("asset") != "BTC" or record.get("mode") == "paper":
                continue
            key = path.stem+"/"+record["state"]
            if db.execute("SELECT 1 FROM notified WHERE key=?", (key,)).fetchone():
                continue
            notice = btc_notice(record,retro=path.stat().st_mtime < activated and record["state"] == "paired")
            if notice and self.publish(notice):
                with db:
                    db.execute("INSERT OR IGNORE INTO notified VALUES (?)",(key,))
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='trades'").fetchone():
            return
        for row_id, raw in db.execute("SELECT id,snapshot FROM trades WHERE id>? ORDER BY id",(paper_id,)):
            trade = json.loads(raw)
            plan = next(p for p in trade["plans"] if p["buy"] == trade["buy"])
            body = f'{plan["buy"]} 买 / {plan["sell"]} 卖 {plan["qty"]} PAXG\n净损益 {Decimal(plan["net"]):+.6f} USDT'
            notice = Notification.create(["cross-spot","PAXG-paper",row_id],"PAXG 跨平台 · 纸上成交",body)
            if not self.publish(notice):
                break
            with db:
                db.execute("UPDATE notify_cursor SET paper_id=?",(row_id,))
