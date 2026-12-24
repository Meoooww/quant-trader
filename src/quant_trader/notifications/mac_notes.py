"""Independent daily Apple Notes notification, with its own schedule and outbox."""
from dataclasses import dataclass
from datetime import datetime, timezone

from quant_trader.validation import reject_if
from quant_trader.data.mac_notes import read_note
from quant_trader.runtime_paths import PATHS
from quant_trader.settings import Schedule, DIGEST_CONFIG, section, table, boolean, integer, schedule, text
from . import digest_delivery
from .jobs import run_job


@dataclass(frozen=True)
class Settings(Schedule):
    note_id: str = ""
    note_name: str = ""
    account: str = ""
    folder: str = ""
    retention_seconds: int = 86400

    @property
    def has_content(self): return bool(self.note_id or self.note_name)


def load_settings(path=DIGEST_CONFIG):
    raw = section("mac_notes", path, required=True)
    names = ("note_id", "note_name", "account", "folder")
    table(raw, {"enabled", "send_time", "timezone", *names, "retention_seconds"}, "mac_notes")
    enabled = boolean(raw.get("enabled", False), "mac_notes.enabled")
    settings = Settings(enabled, *schedule(raw), **{key: text(raw, key, "") for key in names},
                        retention_seconds=integer(raw.get("retention_seconds", 86400), "mac_notes.retention_seconds"))
    reject_if(enabled and not settings.has_content, "启用 mac_notes 时必须填写 note_id 或 note_name")
    reject_if(settings.note_id and settings.note_name, "mac_notes.note_id 与 note_name 只填写一个，避免目标歧义")
    return settings


def queue_note(settings, service, now=None, *, reader=read_note, manual=False):
    notice = digest_delivery.DailyNotice("mac-notes", "mac备忘录", "mac_notes",
                                         retention_seconds=settings.retention_seconds)
    return notice.queue_text(settings, service, lambda _: reader(settings),
                             lambda: now or datetime.now(timezone.utc), manual=manual, error=ValueError)


def perform(settings, service, args):
    if args.action == "preview":
        print(read_note(settings))
        return 0
    return queue_note(settings, service, reader=read_note, manual=args.action == "send")


def status():
    heartbeat = PATHS.service("mac-notes", "main") / "status.json"
    print(heartbeat.read_text() if heartbeat.exists() else "mac备忘录尚未启动。")
    digest_delivery.print_latest(PATHS.notices("mac-notes"), "mac备忘录")


def run(args):
    if args.action == "status":
        status()
        return 0
    return run_job("mac-notes", args, load_settings, perform, 15)
