"""Common dashboard presentation; takes values, never queries a venue."""
from datetime import datetime
from decimal import Decimal
from html import escape
from .equity_chart import equity_chart

def table(columns, rows, empty="暂无记录"):
    head = "".join(f"<th>{escape(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>" for row in rows)
    return f"<div class=scroll><table><tr>{head}</tr>{body}</table></div>" if body else f"<p>{escape(empty)}</p>"

def performance(result, label, currency, chart_id="equity-chart"):
    heading = f"<h2>{escape(label)} · 策略总盈亏 · {currency}</h2>"
    if result is None:
        return f"<section>{heading}<strong>—</strong><p>等待首次权益估值。</p></section>"
    pnl = Decimal(result["pnl"])
    quality = " · 估值已过期" if result["stale"] else ""
    quality += " · 委托或成交待核对，暂按已记录成交估值" if result["pending"] else ""
    at = datetime.fromtimestamp(result["asof"] / 1000).strftime("%m-%d %H:%M:%S")
    summary = f'<section>{heading}<strong class="{"gain" if pnl >= 0 else "loss"}">{pnl:+,.4f}</strong><p>含手续费与持仓浮动盈亏 · 估值时间 {at}{quality}</p></section>'
    if result["budget"] is None:
        return summary + "<p>尚未配置独立本金，权益曲线待资金分配确定后展示。</p>"
    note = "权益＝原始分配本金＋累计策略盈亏；重启不重置，历史空档不补造。"
    return summary + equity_chart(result["points"], result["budget"], chart_id=chart_id, currency=currency) + f"<p>{note}</p>"

def page(title, content, refresh=0):
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">{meta}
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f4f6f7;color:#172a32;font:15px/1.65 sans-serif}}
main{{max-width:1320px;margin:auto;padding:32px 4vw}}a{{color:#136354}}h1{{font-size:30px}}h2{{font-size:19px}}
section{{background:white;border:1px solid #d5dfe1;border-radius:10px;margin:16px 0;padding:20px}}.scroll{{overflow:auto}}
table{{width:100%;border-collapse:collapse;white-space:nowrap}}td,th{{padding:10px 12px;border-bottom:1px solid #e2e8e9;text-align:left}}
strong{{display:block;font-size:34px}}strong,td{{font-variant-numeric:tabular-nums}}.gain{{color:#217655}}.loss{{color:#b64c41}}
.chart-heading,.chart-caption{{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}}svg{{width:100%;min-height:220px}}
button{{padding:7px 10px;margin:4px;border:0;border-radius:6px}}button[aria-pressed=true]{{background:#d8eadf}}
@media(max-width:600px){{.equity-panel{{padding:12px;overflow:auto}}svg{{min-width:580px}}}}
</style><main><nav><a href="http://127.0.0.1:18765/">期现</a> · <a href="http://127.0.0.1:18766/">跨平台</a> · <a href="http://127.0.0.1:18777/">每日通知</a> · <a href="/performance">独立策略历史</a></nav>
<h1>{escape(title)}</h1>{content}</main></html>'''
