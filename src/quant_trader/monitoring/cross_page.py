"""Read-only local dashboard for the BTC demo and PAXG paper watcher."""
from datetime import datetime, timezone
from decimal import Decimal
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import signal
from threading import Event, Thread
import sqlite3
from contextlib import closing

from quant_trader.runtime_paths import PATHS, ROOT
from quant_trader.execution.cross_orders import entries
from quant_trader.monitoring import scan_history
from quant_trader.monitoring.cross_performance import collect, read as read_performance
from quant_trader.monitoring.equity_chart import equity_chart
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


def table(columns, rows, empty):
    if not rows:
        return "<p>" + escape(empty) + "</p>"
    header = "".join(f"<th>{escape(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>"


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
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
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
    result = read_performance(asset)
    if result is None:
        return f'<section><h2>{label} · 策略总盈亏</h2><strong class="pnl">—</strong><p>等待首次权益估值。</p></section>'
    pnl = Decimal(result["pnl"])
    quality = " · 估值已过期" if result["stale"] else ""
    if result["pending"]:
        quality += " · 有未完成交易，按已记录成交暂估"
    at = datetime.fromtimestamp(result["asof"]/1000).astimezone().strftime("%m-%d %H:%M:%S")
    summary = f'<section><h2>{label} · 策略总盈亏 · USDT</h2><strong class="pnl {"gain" if pnl >= 0 else "loss"}">{pnl:+,.4f}</strong><p>含手续费与未配平持仓浮盈亏 · 估值时间 {at}{quality}</p></section>'
    if result["budget"] is None:
        return summary + '<p>尚未配置该策略的独立本金，权益曲线待资金分配确定后展示。</p>'
    chart = equity_chart(result["points"], result["budget"], chart_id="equity-"+asset.lower(), currency="USDT")
    return summary + chart + f'<p class="performance-note">分配本金 {Decimal(result["budget"]):,.4f} USDT；权益＝分配本金＋策略交易净损益。初始库存自身涨跌不计入交易盈亏。曲线自首次采样起记录，历史空档不补造。</p>'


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
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="15"><title>跨平台套利 · 交易看板</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f4f6f7;color:#172a32;font:15px/1.65 Inter,-apple-system,BlinkMacSystemFont,sans-serif}}
main{{max-width:1320px;margin:auto;padding:32px 4vw}}header{{display:flex;align-items:center;justify-content:space-between;gap:12px}}
h1{{font-size:clamp(25px,4vw,39px);margin:0}}a{{color:#136354}}h2{{font-size:19px;margin:0 0 14px}}
section{{background:white;border:1px solid #d5dfe1;border-radius:10px;margin:16px 0;padding:20px}}.scroll{{overflow-x:auto}}
table{{width:100%;border-collapse:collapse;white-space:nowrap;font-variant-numeric:tabular-nums}}th,td{{text-align:left;padding:10px 12px;border-bottom:1px solid #e2e8e9}}th{{color:#52646a;background:#f1f5f4;font-size:13px}}p{{color:#435961}}
.pnl{{display:block;font-size:34px;font-variant-numeric:tabular-nums}}.gain{{color:#217655}}.loss{{color:#b64c41}}
.chart-heading,.chart-caption{{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}}.chart-heading{{align-items:center}}.chart-heading h2{{margin:0}}
.ranges{{display:flex;gap:5px}}.ranges button{{border:0;border-radius:6px;background:#f0f4f1;color:#54655b;padding:7px 10px;cursor:pointer}}.ranges button[aria-pressed=true]{{background:#d8eadf;color:#185638}}
.chart-caption{{font-size:12px;color:#54655b;margin:18px 0 8px}}.equity-panel svg{{display:block;width:100%;min-height:220px}}.performance-note{{font-size:12px;line-height:1.8}}
@media(max-width:600px){{.equity-panel{{padding:12px;overflow-x:auto}}.equity-panel svg{{min-width:580px}}}}
</style><main><header><h1>跨平台套利</h1><nav><a href="http://127.0.0.1:18765/">期现套利 ↗</a> · <a href="http://127.0.0.1:18777/">每日通知 ↗</a></nav></header>
<p>{health} · 最近扫描 {stamp(heartbeat)}（本机时间） · 累计 {int(status.get("cycles",0))} 轮 · 页面每 15 秒刷新</p>
{performance_section("BTC", "BTC 模拟盘")}
{performance_section("PAXG", "PAXG 纸上盘")}
<section><h2>最新扫描</h2>{table(("策略","扫描时间（本机）","方向","预计净收益 USDT","本轮结果"),scans,"等待扫描")}</section>
<section><h2>今日扫描统计</h2><p>按本机日期累计。正收益按轮计数；所有正收益方向都受库存限制时计为库存错过。历史采集启用前的扫描不计入。</p>{table(("标的","首条记录","记录轮数","正收益轮数","库存错过","自动配平成交","扫描错误","最高预计净收益 USDT"),stats,"等待第一轮历史记录")}</section>
<section><h2>BTC 模拟盘交易记录</h2>{table(("决策时间","来源","交易腿","成交量 BTC","成交均价 USDT","手续费","双腿状态","本轮净损益 USDT","交易所订单号"),btc_rows(),"暂无 BTC 交易记录")}</section>
<section><h2>PAXG 纸上成交 · 最近 100 笔</h2>{table(("时间","方向","数量 PAXG","买入均价 USDT","卖出均价 USDT","净损益 USDT"),paper_rows(),"尚无自动纸上成交。")}</section></main></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            self.send_error(404)
            return
        try:
            body = render().encode()
        except (OSError, ValueError, KeyError, sqlite3.Error):
            self.send_error(503, "Dashboard data unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        if str(code) != "200":
            super().log_request(code,size)


def main():
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    sampler = Thread(target=collect, args=(stop,), daemon=True)
    with ThreadingHTTPServer(("127.0.0.1",18766),Handler) as server:
        server.timeout = 1
        sampler.start()
        try:
            while not stop.is_set():
                server.handle_request()
        finally:
            stop.set()
            sampler.join(timeout=10)


if __name__ == "__main__":
    main()
