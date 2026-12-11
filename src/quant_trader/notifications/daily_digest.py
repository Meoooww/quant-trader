"""Scheduled information only; lists and emphasis come entirely from config."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, localcontext
from html import escape
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from quant_trader.data.digest_quotes import PublicQuotes
from quant_trader.data.ipo_calendar import OfflineIpos, PublicIpos, SOURCES
from quant_trader.monitoring.runtime_log import get_logger, setup
from quant_trader.runtime_paths import PATHS
from .config import DEFAULT_CONFIG as NOTIFICATION_CONFIG, build_service, load_settings
from .digest_config import load_digest
from .models import Notification
from .service import WorkerAlreadyRunning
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
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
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


def send_manual(settings, reader, ipo_reader, args):
    """One explicit invocation is one request; transport retries keep its ID."""
    if not settings.has_content:
        print("名单为空，不生成消息。")
        return 2
    channel = load_settings(args.notification_config or NOTIFICATION_CONFIG)
    if channel is None:
        raise ValueError("请先配置并启用 notifications.toml 的 Pushover 通道")
    service = build_service(replace(channel, database=database()))
    try:
        body = render_message(settings, reader, datetime.now(timezone.utc), ipo_reader)
        notice = Notification.create(["daily-digest", "manual", uuid4().hex],
                                     "每日通知", "", ttl=3600, category="daily_digest")
        notice = replace(notice, body=body)
        if not digest_delivery.publish(service, notice) and not service.store.rows(notice.event_id):
            raise RuntimeError("手动通知写入失败")
        print(f"已入队 #{notice.short_id}")
        deadline = time.monotonic() + args.wait
        while True:
            # Another sender may be processing our shared queue. If it exits
            # (e.g. automatic mode is disabled), acquire the lock and continue.
            if service.lock_file is None:
                try:
                    service.start()
                except WorkerAlreadyRunning:
                    pass
            rows = digest_delivery.rows(service.store, notice.event_id)
            if rows and all(row["status"] != "pending" for row in rows):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        for row in rows:
            print(f"{row['status']} error={row['error'] or '-'}")
        print("accepted 仅表示推送服务接受请求；请核对设备实际提醒。")
        return 0 if rows and all(row["status"] == "accepted" for row in rows) else 1
    finally:
        service.close()


def run(args):
    setup()
    service = None
    reader = None
    ipo_reader = None
    try:
        if args.action == "status":
            entry = latest()
            if entry:
                notice, deliveries = entry
                print(notice.title + "\n" + notice.body)
                print(json.dumps(deliveries, ensure_ascii=False))
                print("accepted 仅表示推送服务接受请求；请核对设备实际提醒。")
            else:
                print("尚未生成每日通知。")
            return 0
        reader = OfflineQuotes() if args.offline else PublicQuotes()
        ipo_reader = OfflineIpos() if args.offline else PublicIpos()
        if args.action == "ipo":
            settings = load_digest(args.config)
            if not settings.ipo_calendar or not settings.ipo_calendar.markets:
                print("IPO 日历未配置。")
                return 2
            now = datetime.now(timezone.utc)
            snapshot = ipo_digest.collect(settings, ipo_reader, now)
            print(ipo_digest.render(settings, snapshot, now, links=True))
            print(f"采集时间时区：{settings.timezone.key}；事项日期沿用各市场源站日期。")
            return 1 if any(r.status in {"partial", "unavailable"} for r in snapshot[2]) else 0
        if args.action == "preview":
            settings = load_digest(args.config)
            print(render_message(settings, reader, datetime.now(timezone.utc), ipo_reader) or "名单为空，不生成消息。")
            return 0
        if args.action == "send":
            return send_manual(load_digest(args.config), reader, ipo_reader, args)
        while True:
            try:
                settings = load_digest(args.config)
                if not settings.enabled or not settings.has_content:
                    if service:
                        service.close()
                        service = None
                    result = "disabled" if not settings.enabled else "empty"
                else:
                    if service is None:
                        channel = load_settings(args.notification_config or NOTIFICATION_CONFIG)
                        if channel is None:
                            raise ValueError("请先配置并启用 notifications.toml 的 Pushover 通道")
                        candidate = build_service(replace(channel, database=database()))
                        try:
                            candidate.start()
                        except Exception:
                            candidate.close()
                            raise
                        service = candidate
                    result = queue_daily(settings, service, reader, ipo_reader=ipo_reader)
                if args.action != "watch":
                    print(result)
                    if result in {"disabled", "empty"}:
                        return 2
                    if service:
                        deadline = time.monotonic() + args.wait
                        while time.monotonic() < deadline:
                            if not any(row["status"] == "pending" for row in service.store.rows()):
                                break
                            time.sleep(0.2)
                        if result != "not_due":
                            notice = make_notice(settings, "", datetime.now(timezone.utc))
                            rows = digest_delivery.rows(service.store, notice.event_id)
                            for row in rows:
                                print(f"{row['status']} error={row['error'] or '-'}")
                            print("accepted 仅表示推送服务接受请求；请核对设备实际提醒。")
                            return 0 if rows and all(r["status"] == "accepted" for r in rows) else 1
                    return 0
            except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error) as exc:
                get_logger().error("DAILY_DIGEST_ERROR %s: %s", type(exc).__name__, exc)
                if args.action != "watch":
                    raise
                print(f"每日通知异常：{exc}", flush=True)
                if service:
                    service.close()
                    service = None
            if args.action == "watch":
                time.sleep(15)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error) as exc:
        print(f"每日通知失败：{exc}")
        return 2
    finally:
        if service:
            service.close()
        if isinstance(reader, PublicQuotes):
            reader.close()
        if ipo_reader:
            ipo_reader.close()
