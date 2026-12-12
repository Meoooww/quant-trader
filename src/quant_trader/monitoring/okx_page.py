"""Render a local, auto-refreshing view of the demo watch ledger."""
from datetime import datetime
from decimal import Decimal
from html import escape
import json
import time
from quant_trader.storage import database as connect_database
from quant_trader.runtime_paths import PATHS
from quant_trader.monitoring.basis_performance import performance
from quant_trader.monitoring.html import table, page, performance as performance_html

LABELS = {"unfunded":"等待模拟资金", "scanning":"正在盯盘", "holding":"持有配对仓位", "holding_tail":"持仓有现货尾差",
          "attention":"需要核对", "finished":"本轮结束","paused":"暂停开仓", "residual":"本笔结束，留存尾差",
          "error":"连接或检查异常","closed":"已结清"}


def time_text(seconds):
    return datetime.fromtimestamp(seconds).astimezone().strftime("%m-%d %H:%M:%S")


def usd(value, digits=2):
    return "—" if value is None else f"{Decimal(str(value)):,.{digits}f}"


def render_page(state):
    account = str(state.get("uid",""))
    if not account.isdigit():
        return
    db_path = PATHS.basis_demo(account)
    with connect_database(db_path, readonly=True) as db:
        db.execute("BEGIN")
        strategy = performance(db, "OKX_DEMO/"+account, int(time.time()*1000))
        first = (strategy["start"] if strategy else 0,)
        decisions = db.execute("SELECT start,decision,json_extract(input,'$.plan.sizing'),json_extract(input,'$.plan.qty'),json_extract(input,'$.plan.spot_order_qty') FROM trades WHERE start>=? ORDER BY start DESC LIMIT 8",
                               (first[0],)).fetchall()
        actions = db.execute("""SELECT e.ts,e.trade,e.kind,e.data FROM events e
            WHERE e.received>=? AND (e.kind IN ('risk','close','paired') OR (e.kind='order' AND json_extract(e.data,'$.source') IN ('hedge','recovery')))
            ORDER BY e.seq DESC LIMIT 12""", (first[0],)).fetchall()
        fills = db.execute("""SELECT f.ts,f.data,o.data FROM events f
            LEFT JOIN events o ON o.trade=f.trade AND o.kind='order'
                AND json_extract(o.data,'$.oid')=json_extract(f.data,'$.oid')
            WHERE f.kind='fill' AND f.ts>=? ORDER BY f.seq DESC LIMIT 8""",
                           (first[0],)).fetchall()
    decision_rows = []
    for ts, data, sizing, qty, gross in decisions:
        decision = json.loads(data)
        decision_rows.append((time_text(ts/1000), gross or "—", qty if sizing else "—",usd(decision.get("edge_usd"),6),("已跳过，未下单。" + decision["reason"] if decision["reason"] else "生成委托")))
    fill_rows = []
    for ts,data,order_data in fills:
        fill = json.loads(data)
        order = json.loads(order_data) if order_data else {}
        leg = order.get("leg")
        action = {("spot","buy"):"现货买入", ("spot","sell"):"现货卖出",
                  ("future","sell"):"期货卖出开空", ("future","buy"):"期货买回平空"}.get((leg,order.get("side")), "方向待核对")
        unit = {"spot":" BTC", "future":" 张"}.get(leg,"")
        fill_rows.append((time_text(ts/1000),action,fill["qty"]+unit,fill["px"],fill["fee_ccy"]))
    action_rows = []
    for ts, trade, kind, raw in actions:
        d = json.loads(raw)
        if kind == "paired":
            message = f"双腿已配平，现货和期货空头各 {d['qty_btc']} BTC"
        else:
            message = d["message"] if kind == "risk" else "已退出并核对空仓" if kind == "close" else f"{d['reason']} · {d['leg']} {d['side']} {d['qty']} ({d['order_type']})"
        action_rows.append((time_text(ts/1000), trade, message))
    status = escape(LABELS.get(state.get("mode"),"启动中"))
    quality = " · 心跳已超过三分钟" if time.time()-state["heartbeat"] > 180 else ""
    content = f"<p>{status}{quality} · 合约 {escape(state['contract'])} · 最近心跳 {time_text(state['heartbeat'])}</p><p>{escape(state.get('detail', ''))}</p>"
    content += performance_html(strategy, "BTC 期现套利", "USD")
    content += "<p>按各笔开仓汇率及账本价格估值，仅统计本策略成交与持仓，包含尾差。</p>"
    for title, columns, rows in (
        ("最近开仓判断", ("检查时间","拟买现货 BTC","目标对冲 BTC","预计超出短债 USD","结果"), decision_rows),
        ("组合敞口与处置", ("时间","组合编号","动作或核对结果"), action_rows),
        ("最近套利成交", ("成交时间","交易方向","成交量","价格","手续费币种"), fill_rows)):
        content += f"<section><h2>{title}</h2>{table(columns, rows)}</section>"
    return page("BTC 期现套利", content, refresh=20)


def render(directory, state):
    content = render_page(state)
    if content is None:
        return
    path = directory/"dashboard.html"
    tmp = path.with_suffix(".tmp.html")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)
