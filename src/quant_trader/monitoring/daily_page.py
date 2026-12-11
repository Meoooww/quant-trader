"""Independent, read-only view of the existing daily notification journal."""
from quant_trader.notifications.daily_digest import render_section


def render():
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="30"><title>每日通知</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f3f5f3;color:#17291e;font:15px/1.7 -apple-system,"PingFang SC",sans-serif}}
main{{max-width:1000px;margin:auto;padding:32px 20px}}header{{display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap}}
h1{{margin:0}}h2{{font-size:19px}}a{{color:#217655}}nav{{display:flex;gap:18px}}p{{color:#54655b}}
section{{background:white;border:1px solid #d3ddd6;border-radius:10px;padding:24px;margin-top:24px}}
pre{{font:inherit;font-variant-numeric:tabular-nums}}
</style><main><header><h1>每日通知</h1><nav><a href="http://127.0.0.1:18765/">期现套利</a>
<a href="http://127.0.0.1:18766/">跨平台套利</a></nav></header>
<p>最近一次通知原文及投递状态 · 每 30 秒刷新</p>{render_section()}</main></html>'''
