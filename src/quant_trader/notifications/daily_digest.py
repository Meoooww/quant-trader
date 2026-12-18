"""Scheduled information only; lists and emphasis come entirely from config."""
from contextlib import ExitStack
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, localcontext
from html import escape
from pathlib import Path
import sqlite3

from quant_trader.data.digest_quotes import PublicQuotes
from quant_trader.data.ipo_calendar import OfflineIpos, PublicIpos, SOURCES
from quant_trader.runtime_paths import PATHS
from quant_trader.settings import section, table
from quant_trader.network import http_session, load_proxy
from .digest_config import load_digest as load_settings
from .jobs import run_job
from . import digest_delivery, ipo_digest


DAILY = digest_delivery.DailyNotice("daily-digest", "每日通知", "daily_digest")


def database():
    return PATHS.notices(DAILY.name)


def render_message(settings, reader, now, ipo_reader=None):
    lines, manual_ipos, cache = [], [], {}
    for item in settings.items:
        prefix = "* " if item.focus else ""
        if item.category == "ipo":
            manual_ipos.append(f"{prefix}IPO：{item.name}（{item.event}）")
            continue
        key = (item.provider, item.symbol, item.category, item.currency)
        if key not in cache:
            cache[key] = reader.read(item, now)
        quote = cache[key]
        if quote is None:
            lines.append(f"{prefix}{item.name}：None")
            continue
        with localcontext() as context:
            context.prec = max(context.prec, quote.price.adjusted() + 1 + item.decimal_places)
            rounded = quote.price.quantize(Decimal(1).scaleb(-item.decimal_places), rounding=ROUND_DOWN)
        # Avoid displaying negative zero after truncation.
        value = format(abs(rounded) if rounded == 0 else rounded, "f")
        lines.append(f"{prefix}{item.name}：{value}")
    if settings.ipo_calendar and settings.ipo_calendar.markets:
        snapshot = ipo_digest.collect(settings, ipo_reader, now)
        if rendered := ipo_digest.render(settings, snapshot, now, compact=True):
            lines.append(rendered)
    return "\n".join(lines + manual_ipos)


def queue_daily(settings, service, reader, now=None, force=False, ipo_reader=None):
    state, _ = DAILY.queue_text(settings, service, lambda at: render_message(settings, reader, at, ipo_reader),
                                lambda: now or datetime.now(timezone.utc), force=force)
    return state


def latest(path=None):
    return digest_delivery.latest(Path(path or database()), DAILY.title)


def render_section(path=None):
    try:
        entry = latest(path)
        if entry is None:
            content = "<p>尚未生成每日通知。IPO 自动采集三地日历，其余名单和重点由配置指定。</p>"
        else:
            notice, deliveries = entry
            labels = {"pending": "待发送", "accepted": "推送服务已接受", "failed": "发送失败", "expired": "已过期"}
            status = "；".join(labels.get(state, state) + (f"（{error}）" if error else "") for _, state, error in deliveries)
            content = (f"<p>{escape(notice.title)} · {escape(status)}</p>"
                       f'<pre style="white-space:pre-wrap;overflow-wrap:anywhere">{escape(notice.body)}</pre>')
    except (OSError, sqlite3.Error, ValueError, TypeError):
        content = "<p>每日通知记录暂不可用，请检查日志及通知账本。</p>"
    sources = " · ".join(f'<a href="{escape(url)}" target="_blank" rel="noopener">{name} IPO</a>'
                         for name, _, url in SOURCES.values())
    return f'<section id="daily-digest"><h2>每日通知</h2>{content}<p>IPO 源站：{sources}</p></section>'


class OfflineQuotes:
    def read(self, item, now): return None


def _http_session(config):
    table(section("daily_digest", config), {"proxy"}, "api.toml daily_digest")
    return http_session(load_proxy("daily_digest", config))


def perform(settings, service, args):
    with ExitStack() as stack:
        api_config = Path(args.config).with_name("api.toml")
        reader = OfflineQuotes() if args.offline else PublicQuotes(session=_http_session(api_config), config=api_config)
        if not args.offline:
            stack.callback(reader.close)
        ipo_reader = OfflineIpos() if args.offline else PublicIpos(session=_http_session(api_config), config=api_config)
        stack.callback(ipo_reader.close)
        now = datetime.now(timezone.utc)
        if args.action == "ipo":
            if not settings.ipo_calendar or not settings.ipo_calendar.markets: return 2
            snapshot = ipo_digest.collect(settings, ipo_reader, now)
            print(ipo_digest.render(settings, snapshot, now, links=True))
            return int(any(r.status in {"partial", "unavailable"} for r in snapshot[2]))
        if args.action == "preview":
            print(render_message(settings, reader, now, ipo_reader) or "名单为空，不生成消息。")
            return 0
        if args.action == "send" and not settings.has_content:
            return "empty", None
        return DAILY.queue_text(settings, service, lambda at: render_message(settings, reader, at, ipo_reader),
                                lambda: datetime.now(timezone.utc), manual=args.action == "send")


def run(args):
    if args.action == "status":
        digest_delivery.print_latest(database(), DAILY.title)
        return 0
    return run_job(DAILY.name, args, load_settings, perform, 15)
