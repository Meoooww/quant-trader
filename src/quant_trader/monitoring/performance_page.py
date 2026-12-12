"""Independent strategy history page shared by every local dashboard."""
from decimal import Decimal
from datetime import datetime
from html import escape
from urllib.parse import urlencode

from .html import page, performance
from .performance import PerformanceService


def render(strategy=None):
    service = PerformanceService()
    choices = service.strategies()
    strategy = strategy or (choices[0]["id"] if choices else None)
    links = " · ".join(f'<a href="/performance?{urlencode({"strategy": row["id"]})}">{escape(row["name"])}</a>'
                       for row in choices)
    content = "<p>尚无策略历史。</p>"
    if strategy:
        report = service.history(strategy)
        result = report["performance"]
        content = f'<h1>{escape(report["name"])}</h1>'
        if result is None:
            content += '<p>尚无盈亏记录。</p>'
        else:
            content += performance(result, report["name"], report["currency"])
            daily = {}
            for point in result["history"]:
                daily[datetime.fromtimestamp(point["ts"] / 1000).strftime("%Y-%m-%d")] = point
            rows = "".join(f'<tr><td>{day}</td><td>{Decimal(p["pnl"]):+,.4f}</td>'
                           f'<td>{format(Decimal(p["equity"]), ",.4f") if p["equity"] is not None else "—"}</td></tr>'
                           for day, p in list(daily.items())[-30:][::-1])
            content += f'<h2>最近 30 个记录日</h2><p>各日最后一条记录；盈亏为累计值，按本机日期展示。</p><table><tr><th>日期</th><th>累计盈亏</th><th>策略权益</th></tr>{rows}</table>'
        content += f'<p><a href="/api/performance?{urlencode({"strategy": strategy})}">下载完整盈亏历史 JSON</a></p>'
    return page("策略盈亏历史", f"<nav>{links}</nav>" + content)
