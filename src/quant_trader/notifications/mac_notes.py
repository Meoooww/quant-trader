"""Independent daily Apple Notes notification, with its own schedule and outbox."""
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
import json
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from quant_trader.data.mac_notes import read_note
from quant_trader.runtime_paths import PATHS
from quant_trader.settings import DIGEST_CONFIG, section, table, boolean, integer
from quant_trader.storage import database
from . import digest_delivery
from .jobs import run_job
from .models import Notification


@dataclass(frozen=True)
class Settings:
    enabled: bool
    send_time: time
    timezone: ZoneInfo
    note_id: str = ""
    note_name: str = ""
    account: str = ""
    folder: str = ""
    retention_seconds: int = 86400

    @property
    def has_content(self):
        return bool(self.note_id or self.note_name)


def load_settings(path=DIGEST_CONFIG):
    raw = section("mac_notes", path, required=True)
    table(raw, {"enabled", "send_time", "timezone", "note_id", "note_name", "account", "folder",
                "retention_seconds"}, "mac_notes")
    enabled = boolean(raw.get("enabled", False), "mac_notes.enabled")
    clock = raw.get("send_time", "11:00")
    if not isinstance(clock, str) or not re.fullmatch(r"\d{2}:\d{2}", clock):
        raise ValueError("mac_notes.send_time 必须使用 HH:MM 格式")
    fields = {}
    for key in ("note_id", "note_name", "account", "folder", "timezone"):
        value = raw.get(key, "Asia/Shanghai" if key == "timezone" else "")
        if not isinstance(value, str) or any(ord(c) < 32 for c in value):
            raise ValueError("mac_notes." + key + " 必须是单行文字")
        fields[key] = value.strip()
    settings = Settings(enabled, time.fromisoformat(clock), ZoneInfo(fields.pop("timezone")),
                        **fields, retention_seconds=integer(raw.get("retention_seconds", 86400),
                                                           "mac_notes.retention_seconds", 0))
    if enabled and not settings.has_content:
        raise ValueError("启用 mac_notes 时必须填写 note_id 或 note_name")
    if settings.note_id and settings.note_name:
        raise ValueError("mac_notes.note_id 与 note_name 只填写一个，避免目标歧义")
    return settings


def make_notice(settings, body, now, *, manual=False):
    local = now.astimezone(settings.timezone)
    midnight = datetime.combine(local.date() + timedelta(days=1), time.min, settings.timezone)
    ttl = 3600 if manual else min(3600, midnight.timestamp() - now.timestamp())
    identity = ["mac-notes", "manual", uuid4().hex] if manual else ["mac-notes", local.date().isoformat()]
    notice = Notification.create(identity, "mac备忘录", "", ttl=ttl, now=now.timestamp(), category="mac_notes")
    return replace(notice, body=body, retention_seconds=settings.retention_seconds)


def queue_note(settings, service, now=None, *, reader=read_note):
    live_clock = now is None
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(settings.timezone)
    if not settings.enabled:
        return "disabled", None
    if not settings.has_content:
        return "empty", None
    if local.time() < settings.send_time:
        return "not_due", None
    identity = make_notice(settings, "", now)
    if service.store.rows(identity.event_id):
        return "already_queued", identity
    body = reader(settings)
    if live_clock:
        now = datetime.now(timezone.utc)
        if now.astimezone(settings.timezone).date() != local.date():
            return "date_changed", None
    notice = make_notice(settings, body, now)
    if digest_delivery.publish(service, notice):
        return "queued", notice
    if service.store.rows(notice.event_id):
        return "already_queued", notice
    raise ValueError("mac备忘录写入失败，尚未标记当日已发送")


def perform(settings, service, args):
    if args.action == "preview":
        print(read_note(settings))
        return 0
    if args.action == "send":
        body = read_note(settings)
        notice = make_notice(settings, body, datetime.now(timezone.utc), manual=True)
        if not digest_delivery.publish(service, notice):
            raise ValueError("mac备忘录手动通知写入失败")
        return "queued", notice
    return queue_note(settings, service)


def status():
    heartbeat = PATHS.service("mac-notes", "main") / "status.json"
    print(heartbeat.read_text() if heartbeat.exists() else "mac备忘录尚未启动。")
    path = PATHS.notices("mac-notes")
    if not path.exists():
        print("尚未生成mac备忘录通知。")
        return
    with database(path, readonly=True, timeout=1) as db:
        row = db.execute("SELECT event_id FROM notifications ORDER BY created_at DESC, event_id LIMIT 1").fetchone()
        if row is None:
            print("尚未生成mac备忘录通知。")
            return
        root = row[0].split(":", 1)[0]
        parts = db.execute("SELECT payload FROM notifications WHERE event_id=? OR event_id LIKE ? ORDER BY event_id",
                           (root, root + ":%")).fetchall()
        print("mac备忘录\n" + "".join(json.loads(p[0])["body"] for p in parts))
        rows = db.execute("SELECT channel,status,error FROM deliveries WHERE event_id=? OR event_id LIKE ? ORDER BY event_id",
                          (root, root + ":%")).fetchall()
        print(json.dumps(rows, ensure_ascii=False))


def run(args):
    if args.action == "status":
        status()
        return 0
    return run_job("mac-notes", args, load_settings, perform, 15)
