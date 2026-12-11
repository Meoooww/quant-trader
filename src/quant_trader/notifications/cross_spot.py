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
    if state == "paired" and record.get("retained_spot"):
        title = f"BTC 跨平台{mode} · 留现货结束"
    if retro:
        title = "历史补发 · " + title
    venue = {"okx":"OKX", "binance":"币安"}
    body = f'{venue[plan["buy"]]} 买 / {venue[plan["sell"]]} 卖，目标 {plan["qty"]} BTC'
    if state == "paired":
        net = record.get("net_usdt_at_buy_price")
        label = "估算净损益" if record.get("pnl_estimated") else "净损益"
        if record.get("retained_spot"):
            body += f'\n本笔保留 {record["inventory_change"]} BTC，价值未超过阈值，允许继续交易'
            label += "（含保留现货估值）"
        else:
            body += '\n已配平'
        body += '，' + (f'{label} {Decimal(net):+.6f} USDT' if net is not None else '损益待核算')
        if record.get("accounting_pending"):
            body += '（成交明细待补）'
    else:
        body += "\n暂停新开仓，需核对订单及敞口"
        if record.get("recovery_block"):
            body += "\n" + record["recovery_block"]
        if record.get("attention_reason") == "residual_after_accounting":
            body += f'\n实际手续费补齐后尾差超限：{record["residual_usdt"]} USDT'
    identity = ["cross-spot", record["id"], state]
    if state == "attention" and record.get("attention_reason"):
        identity.append(record["attention_reason"])
    return Notification.create(identity,title,body+"\n交易 "+record["id"],
                               priority=int(state == "attention"),
                               category="alert" if state == "attention" else "trade")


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
            record = json.loads(path.read_text())
            if record.get("asset") != "BTC" or record.get("mode") == "paper":
                continue
            key = path.stem+"/"+record["state"]
            if record["state"] == "attention" and record.get("attention_reason"):
                key += "/"+record["attention_reason"]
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
            notice = Notification.create(["cross-spot","PAXG-paper",row_id],"PAXG 跨平台 · 纸上成交",body,
                                         category="trade")
            if not self.publish(notice):
                break
            with db:
                db.execute("UPDATE notify_cursor SET paper_id=?",(row_id,))
