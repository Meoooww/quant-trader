"""Read-only local dashboard for the BTC demo and PAXG paper watcher."""
from datetime import datetime, timezone
from decimal import Decimal
from .http import serve
import json
import signal
from threading import Event
import sqlite3

from quant_trader.storage import database as connect_database
from quant_trader.runtime_paths import PATHS
from quant_trader.execution.cross_orders import entries
from quant_trader.monitoring import scan_history
from quant_trader.monitoring.cross_performance import collect, read as read_performance
from quant_trader.monitoring.html import table, page, performance
DATA = PATHS.cross_journal("demo")
VENUES = {"okx": "OKX", "binance": "币安"}


def stamp(value):
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone().strftime("%m-%d %H:%M:%S")


def amount(value):
    if value is None:
        return "—"
    return f"{Decimal(str(value)):.6f}"


def btc_rows():
    rows = []
    for path in DATA.glob("*.json"):
        trade = json.loads(path.read_text())
        if trade.get("asset") != "BTC" or trade.get("mode") == "paper":
            continue
        plan = trade["plan"]
        ts = trade["books"]["binance"]["received_at"]
        source = "演练" if trade["mode"] == "drill" else ("自动" if trade.get("source") == "watch" else "手动")
        state = {"paired":"已配平","attention":"待核对","no_fill":"未成交"}.get(trade["state"],trade["state"])
        if trade.get("retained_spot"):
            state = "已结束 · 留现货"
        if trade.get("accounting_pending"):
            state += " · 明细待补"
        net = amount(trade.get("net_usdt_at_buy_price"))
        if trade.get("pnl_estimated") and net != "—":
            net += "（估算）"
        for key, side, order in entries(trade):
            label = {"buy":"买", "sell":"卖"}[side]
            recovery = isinstance(key, int)
            order = order or {}
            fills = order.get("fills",[])
            qty = sum(Decimal(str(f[1])) for f in fills)
            value = sum(Decimal(str(f[2])) for f in fills)
            fee = " / ".join(f"{format(Decimal(str(f[4])), 'f')} {f[3]}" for f in fills)
            row_ts = trade["recoveries"][key]["at"] if recovery else ts
            rows.append((row_ts, [stamp(row_ts),"恢复" if recovery else source,VENUES[plan[side]]+" "+label,
                          order.get("qty","—"), f"{value/qty:.2f}" if qty else "—",fee or "—",
                          state,net if key=="buy" else "—",
                          order.get("order","—")]))
    rows.sort(key=lambda r:r[0],reverse=True)
    return [r[1] for r in rows]


def paper_rows():
    db = PATHS.paper_wallet
    if not db.exists():
        return []
    with connect_database(db, readonly=True) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='trades'").fetchone():
            return []
        rows = []
        for ts, raw in conn.execute("SELECT ts,snapshot FROM trades ORDER BY id DESC LIMIT 100"):
            trade = json.loads(raw)
            plan = next(p for p in trade["plans"] if p["buy"] == trade["buy"])
            rows.append((stamp(ts),VENUES[plan["buy"]]+" 买 → "+VENUES[plan["sell"]]+" 卖",
                         plan["qty"],amount(plan["buy_avg"]),amount(plan["sell_avg"]),amount(plan["net"])))
        return rows


def performance_section(asset, label):
    return performance(read_performance(asset), label, "USDT", "equity-"+asset.lower())


def render():
    status_path = PATHS.cross_watch / "status.json"
    status = json.loads(status_path.read_text()) if status_path.exists() else {}
    heartbeat = status.get("heartbeat")
    fresh = heartbeat and (datetime.now(timezone.utc)-datetime.fromisoformat(heartbeat)).total_seconds() < 90
    health = "运行中" if fresh and status.get("mode") == "running" else "心跳已停止或尚未收到"
    scans = []
    btc = status.get("BTC",{})
    btc_time = stamp(btc.get("at"))
    for plan in btc.get("plans",[]):
        scans.append(("BTC 模拟盘",btc_time,VENUES[plan["buy"]]+" 买 → "+VENUES[plan["sell"]]+" 卖",
                      amount(plan["limit_net"]),"、".join(plan["blocked"]) or "满足条件"))
    if not scans:
        scans.append(("BTC 模拟盘",btc_time,btc.get("id","—"),amount(btc.get("net_usdt")),
                      btc.get("error") or btc.get("state") or "等待扫描"))
    gold = status.get("PAXG",{})
    stats = []
    for asset in ("BTC","PAXG"):
        try:
            row = scan_history.today(scan_history.database(asset),asset)
        except sqlite3.Error:
            row = None
        if row:
            first, samples, positive, missed, fills, errors, best = row
            stats.append((asset,datetime.fromtimestamp(first/1000).strftime("%H:%M:%S"),samples,
                          positive,missed,fills,errors,amount(best)))
    scans.append(("PAXG 纸上盘",stamp(gold.get("at")),"最优方向",amount(gold.get("best_net_usdt")),gold.get("error") or
                  {"scan":"本轮未成交","same_book":"盘口已处理","paper_fill":"已模拟成交"}.get(gold.get("action"),"等待扫描")))
    content = f"<p>{health} · 最近扫描 {stamp(heartbeat)} · 累计 {int(status.get('cycles',0))} 轮</p>"
    content += performance_section("BTC", "BTC 模拟盘") + performance_section("PAXG", "PAXG 纸上盘")
    content += "<p>初始库存自身涨跌不计入交易盈亏；扫描统计按本机日期累计。</p>"
    for title, columns, rows in (
        ("最新扫描", ("策略","扫描时间","方向","预计净收益 USDT","本轮结果"), scans),
        ("今日扫描统计", ("标的","首条记录","轮数","正收益","库存错过","配平成交","错误","最高预计收益"), stats),
        ("BTC 模拟盘交易记录", ("时间","来源","交易腿","BTC 成交量","均价 USDT","手续费","状态","本轮损益 USDT","订单号"), btc_rows()),
        ("PAXG 纸上成交 · 最近 100 笔", ("时间","方向","数量","买入均价","卖出均价","净损益"), paper_rows())):
        content += f"<section><h2>{title}</h2>{table(columns, rows)}</section>"
    return page("跨平台套利", content, refresh=15)



def main():
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    serve(render, ("127.0.0.1", 18766), stop, collector=collect)


if __name__ == "__main__":
    main()
