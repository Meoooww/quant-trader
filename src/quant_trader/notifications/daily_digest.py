"""Scheduled information only; lists and emphasis come entirely from config."""
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, localcontext
from html import escape
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from quant_trader.storage import database as connect_database
from quant_trader.data.digest_quotes import PublicQuotes
from quant_trader.data.ipo_calendar import OfflineIpos, PublicIpos, SOURCES
from quant_trader.runtime_paths import PATHS
from quant_trader.settings import section, table
from quant_trader.network import http_session, load_proxy
from .digest_config import load_digest
from .models import Notification
from .jobs import run_job
from . import digest_delivery, ipo_digest


def database():
    return PATHS.notices("daily-digest")


def render_message(settings, reader, now, ipo_reader=None):
    lines = []
    manual_ipos = []
    cache = {}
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
    message = list(lines)
    if settings.ipo_calendar and settings.ipo_calendar.markets:
        snapshot = ipo_digest.collect(settings, ipo_reader, now)
        rendered = ipo_digest.render(settings, snapshot, now, compact=True)
        if rendered:
            message.append(rendered)
    message.extend(manual_ipos)
    return "\n".join(message)


def make_notice(settings, body, now):
    local = now.astimezone(settings.timezone)
    midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), settings.timezone)
    ttl = min(3600, midnight.timestamp() - now.timestamp())
    notice = Notification.create(["daily-digest", local.date().isoformat()],
                                 "每日通知", "", ttl=ttl, now=now.timestamp(), category="daily_digest")
    return replace(notice, body=body)


def queue_daily(settings, service, reader, now=None, force=False, ipo_reader=None):
    live_clock = now is None
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(settings.timezone)
    if not settings.enabled:
        return "disabled"
    if not settings.has_content:
        return "empty"
    if not force and local.time() < settings.send_time:
        return "not_due"
    identity = make_notice(settings, "", now)
    if service.store.rows(identity.event_id):
        return "already_queued"
    body = render_message(settings, reader, now, ipo_reader)
    if live_clock:
        now = datetime.now(timezone.utc)
        if now.astimezone(settings.timezone).date() != local.date():
            return "date_changed"
    notice = make_notice(settings, body, now)
    if digest_delivery.publish(service, notice):
        return "queued"
    if service.store.rows(notice.event_id):
        return "already_queued"
    raise RuntimeError("每日通知写入失败；尚未标记当日已发送")


def latest(path=None):
    path = Path(path or database())
    if not path.exists():
        return None
    # Dashboard/status never create a database or start a sender.
    with connect_database(path, readonly=True, timeout=1) as db:
        row = db.execute("SELECT payload FROM notifications ORDER BY created_at DESC LIMIT 1").fetchone()
        if row is None:
            return None
        last = Notification(**json.loads(row[0]))
        root = last.event_id.split(":", 1)[0]
        parts = [Notification(**json.loads(r[0])) for r in db.execute(
            "SELECT payload FROM notifications WHERE event_id=? OR event_id LIKE ? ORDER BY event_id",
            (root, root + ":%"))]
        notice = parts[0]
        if len(parts) > 1:
            notice = replace(notice, title="每日通知", body="".join(part.body for part in parts))
        deliveries = db.execute(
            "SELECT channel,status,error FROM deliveries WHERE event_id=? OR event_id LIKE ? ORDER BY event_id",
            (root, root + ":%")).fetchall()
    return notice, deliveries


def render_section(path=None):
    try:
        entry = latest(path)
        if entry is None:
            content = "<p>尚未生成每日通知。IPO 自动采集三地日历，其余名单和重点由配置指定。</p>"
        else:
            notice, deliveries = entry
            labels = {"pending": "待发送", "accepted": "推送服务已接受", "failed": "发送失败", "expired": "已过期"}
            status = "；".join(labels.get(state, state) + (f"（{error}）" if error else "")
                               for _, state, error in deliveries)
            content = (f"<p>{escape(notice.title)} · {escape(status)}</p>"
                       f'<pre style="white-space:pre-wrap;overflow-wrap:anywhere">{escape(notice.body)}</pre>')
    except (OSError, sqlite3.Error, ValueError, TypeError):
        content = "<p>每日通知记录暂不可用，请检查日志及通知账本。</p>"
    sources = " · ".join(f'<a href="{escape(url)}" target="_blank" rel="noopener">{name} IPO</a>'
                         for name, _, url in SOURCES.values())
    return f'<section id="daily-digest"><h2>每日通知</h2>{content}<p>IPO 源站：{sources}</p></section>'


class OfflineQuotes:
    def read(self, item, now):
        return None


def _http_session(config):
    table(section("daily_digest", config), {"proxy"}, "api.toml daily_digest")
    return http_session(load_proxy("daily_digest", config))


def perform(settings, service, args):
    with ExitStack() as stack:
        api_config = Path(args.config).with_name("api.toml")
        reader = OfflineQuotes() if args.offline else PublicQuotes(
            session=_http_session(api_config), config=api_config)
        if not args.offline:
            stack.callback(reader.close)
        ipo_reader = OfflineIpos() if args.offline else PublicIpos(
            session=_http_session(api_config), config=api_config)
        stack.callback(ipo_reader.close)
        now = datetime.now(timezone.utc)
        if args.action == "ipo":
            if not settings.ipo_calendar or not settings.ipo_calendar.markets:
                return 2
            snapshot = ipo_digest.collect(settings, ipo_reader, now)
            print(ipo_digest.render(settings, snapshot, now, links=True))
            return int(any(r.status in {"partial", "unavailable"} for r in snapshot[2]))
        if args.action == "preview":
            print(render_message(settings, reader, now, ipo_reader) or "名单为空，不生成消息。")
            return 0
        if args.action == "send":
            if not settings.has_content:
                return "empty", None
            body = render_message(settings, reader, now, ipo_reader)
            notice = replace(Notification.create(["daily-digest", "manual", uuid4().hex],
                "每日通知", "", ttl=3600, category="daily_digest"), body=body)
            if not digest_delivery.publish(service, notice) and not service.store.rows(notice.event_id):
                raise RuntimeError("手动通知写入失败")
            return "queued", notice
        state = queue_daily(settings, service, reader, ipo_reader=ipo_reader)
        notice = make_notice(settings, "", datetime.now(timezone.utc)) if state in {"queued", "already_queued"} else None
        return state, notice


def run(args):
    if args.action == "status":
        entry = latest()
        print(entry[0].body if entry else "尚未生成每日通知。")
        if entry:
            print(json.dumps(entry[1], ensure_ascii=False))
        return 0
    return run_job("daily-digest", args, load_digest, perform, 15)
