"""IPO calendar display with user-defined event and market ordering."""
from dataclasses import replace
from datetime import date, timedelta

from quant_trader.data.ipo_calendar import OfflineIpos, SOURCES


def collect(settings, reader, now):
    config = settings.ipo_calendar
    today = now.astimezone(settings.timezone).date()
    start = today - timedelta(days=config.days_back)
    end = today + timedelta(days=config.days_ahead)
    reader = reader or OfflineIpos()
    results = []
    for market in config.markets:
        result = reader.read(market, start, end)
        def order(event):
            if event.day is None:
                rank, stamp = 2, date.max.toordinal()
            elif event.day >= today:
                rank, stamp = 0, event.day.toordinal()
            else:
                rank, stamp = 1, -event.day.toordinal()
            return rank, stamp, event.symbol, event.name, event.kind
        results.append(replace(result, events=tuple(sorted(result.events, key=order))))
    return start, end, tuple(results)


def render_compact(settings, results):
    labels = {"招股日期": "申购", "申购": "申购", "上市日期": "上市", "上市": "上市",
              "富途认购中（截止）": "申购"}
    market_order = {"HK": 0, "US": 1, "CN": 2}
    groups = {"申购": [], "上市": []}
    messages = []
    for result in results:
        for index, event in enumerate(result.events):
            label = labels.get(event.kind)
            if label is None:
                continue
            prefix = "* " if f"{result.market}:{event.symbol}" in settings.ipo_calendar.focus else ""
            groups[label].append(((market_order[result.market], index),
                                  f"{prefix}{result.market}{event.name}"))
        status = {"offline": "未抓取（离线预览）", "unavailable": "抓取失败，暂无数据",
                  "partial": "部分抓取失败，结果可能不完整"}.get(result.status)
        if status:
            messages.append(f"{result.market}{status}")
    paragraphs = [f"IPO{label}：" + "，".join(text for _, text in sorted(rows))
                  for label, rows in groups.items() if rows]
    if messages:
        paragraphs.append("IPO：" + "，".join(messages))
    return "\n".join(paragraphs) or "IPO：暂无申购或上市事项"


def render(settings, snapshot, now, links=False, compact=False):
    start, end, results = snapshot
    if not results:
        return ""
    if compact:
        return render_compact(settings, results)
    stamp = now.astimezone(settings.timezone).strftime("%Y-%m-%d %H:%M")
    lines = [f"IPO日历 {start}～{end}（采集 {stamp}）"]
    for result in results:
        market, source, url = SOURCES[result.market]
        lines.append(f"{market}IPO · {source}")
        if result.market in {"HK", "US"}:
            lines.append("仅富途近期名单，不含完整历史日历" +
                         ("；认购截止按富途口径" if result.market == "HK" else "；上市日期为预计日期"))
        if result.status == "offline":
            lines.append("未抓取（离线预览）")
        elif result.status == "unavailable":
            lines.append("抓取失败，暂无数据")
        elif result.status == "partial":
            lines.append("部分抓取失败，以下可能不完整")
        elif not result.events:
            lines.append("所查日历在该时段无记录")
        for event in result.events:
            prefix = "* " if f"{result.market}:{event.symbol}" in settings.ipo_calendar.focus else ""
            symbol = f" {event.symbol}" if event.symbol else ""
            date_text = event.day.isoformat() if event.day else "日期待确认"
            lines.append(f"{prefix}{event.name}{symbol}：{event.kind} {date_text}")
        if links:
            lines.append(url)
    return "\n".join(lines)
