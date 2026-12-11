"""Render a local, auto-refreshing view of the demo watch ledger."""
from datetime import datetime
from decimal import Decimal
from html import escape
import json
import sqlite3
import time
from contextlib import closing
from quant_trader.runtime_paths import PATHS
from quant_trader.monitoring.basis_performance import performance
from quant_trader.monitoring.equity_chart import equity_chart

LABELS = {"unfunded":"等待模拟资金", "scanning":"正在盯盘", "holding":"持有配对仓位", "holding_tail":"持仓有现货尾差",
          "attention":"需要核对", "finished":"本轮结束","paused":"暂停开仓", "residual":"本笔结束，留存尾差",
          "error":"连接或检查异常","closed":"已结清"}


def time_text(seconds):
    return datetime.fromtimestamp(seconds).astimezone().strftime("%m-%d %H:%M:%S")


def usd(value, digits=2):
    return "—" if value is None else f"{Decimal(str(value)):,.{digits}f}"


def table(headings, rows):
    head = "".join(f"<th>{escape(h)}</th>" for h in headings)
    cells = "".join("<tr>"+"".join(f"<td>{escape(str(v))}</td>" for v in row)+"</tr>" for row in rows)
    return f"<div class=scroll><table><thead><tr>{head}</tr></thead><tbody>{cells}</tbody></table></div>"


def render_page(state):
    account = str(state.get("uid",""))
    if not account.isdigit():
        return
    db_path = PATHS.basis_demo(account)
    with closing(sqlite3.connect(db_path.as_uri()+"?mode=ro",uri=True)) as db:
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
    if strategy:
        pnl = Decimal(strategy["pnl"])
        pnl_text = ("+" if pnl > 0 else "") + usd(pnl, 4)
        quality = " · 估值已过期" if strategy["stale"] else ""
        if strategy["pending"]:
            quality += " · 委托待核对，暂按已记录成交估值"
        performance_html = f'''<article class="performance"><span>策略总盈亏 · USD</span>
<strong class="{'gain' if pnl >= 0 else 'loss'}">{pnl_text}</strong>
<p>含已实现、持仓浮动盈亏及手续费 · 估值时间 {time_text(strategy['asof']/1000)}{quality}</p></article>
{equity_chart(strategy['points'], strategy['budget'])}
<p class="performance-note">起始资金 {usd(strategy['budget'])} USD · 自 {time_text(strategy['start']/1000)} 首次记录策略预算起累计，续跑不重置。<br>
权益＝策略预算本金＋累计策略盈亏；仅统计该期现策略的成交和持仓，包含尾差。未平仓按账本价格及各笔开仓汇率估值，曲线缺失区间留空。</p>'''
    else:
        performance_html = '<article class="performance">策略总盈亏 · USD<strong>—</strong><p>尚无策略预算记录，等待确定统计起点。</p></article>'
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
    content = f"""<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="20">
<title>OKX 模拟盘 · BTC 期现套利</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f3f5f3;color:#17291e;font:15px Inter,"PingFang SC",sans-serif}}
main{{max-width:1000px;margin:auto;padding:35px 20px}}header,.cards{{display:flex;align-items:center;gap:16px;flex-wrap:wrap}}
header{{justify-content:space-between}}h1{{font-size:30px;margin:5px 0}}small,p{{color:#54655b}}h2{{font-size:18px;margin:26px 0 10px}}
.tag{{background:#d8eadf;border-radius:12px;padding:7px 13px}}article,.scroll{{border:1px solid #d3ddd6;background:white;border-radius:10px}}
article{{padding:18px;flex:1;min-width:170px}}strong{{display:block;font-size:26px;margin-top:8px}}table{{width:100%;border-collapse:collapse;text-align:left}}
.scroll{{overflow:auto}}td,th{{padding:10px 14px;border-bottom:1px solid #e3e9e4}}th{{color:#54655b;font-weight:500}}strong,td{{font-variant-numeric:tabular-nums}}
.performance{{margin-top:24px;padding:24px 26px}}.performance strong{{font-size:36px}}.performance p{{margin-bottom:0;font-size:13px}}
.gain{{color:#217655}}.loss{{color:#b64c41}}.equity-panel{{margin-top:18px;padding:22px;background:white;border:1px solid #d3ddd6;border-radius:10px}}
.chart-heading,.chart-caption{{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}}.chart-heading{{align-items:center}}.chart-heading h2{{margin:0}}
.ranges{{display:flex;gap:5px}}.ranges button{{border:0;border-radius:6px;background:#f0f4f1;color:#54655b;padding:7px 10px;cursor:pointer}}.ranges button[aria-pressed=true]{{background:#d8eadf;color:#185638}}
.chart-caption{{font-size:12px;color:#54655b;margin:18px 0 8px}}#equity-chart{{display:block;width:100%;min-height:220px;touch-action:pan-y}}.performance-note{{font-size:12px;line-height:1.8}}
@media(max-width:600px){{.equity-panel{{padding:12px}}#equity-chart{{min-width:580px}}.equity-panel{{overflow-x:auto}}#chart-hover{{display:none}}}}
</style><main><header><div><small>OKX 模拟交易</small><h1>BTC 期现套利</h1></div><span class="tag">{status}</span></header>
<p>合约 {escape(state['contract'])} · 最近心跳 {time_text(state['heartbeat'])} <span id="stale"></span></p>
<p>{escape(state.get("detail",""))}</p>
{performance_html}
<h2>最近开仓判断</h2>{table(("检查时间","拟买现货 BTC","目标对冲 BTC","预计超出短债 USD","结果"),decision_rows)}
<h2>组合敞口与处置</h2>{table(("时间","组合编号","动作或核对结果"),action_rows) if action_rows else '<p>本轮暂无处置。</p>'}
<h2>最近套利成交</h2>{table(("成交时间","交易方向","成交量","价格","手续费币种"),fill_rows) if fill_rows else '<p>本轮暂无套利成交。</p>'}
<script>if(Date.now()/1000-{int(state['heartbeat'])}>180)document.getElementById('stale').textContent=' · 心跳已超过三分钟';</script></main></html>"""
    return content


def render(directory, state):
    content = render_page(state)
    if content is None:
        return
    path = directory/"dashboard.html"
    tmp = path.with_suffix(".tmp.html")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)
