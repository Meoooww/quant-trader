"""Lossless splitting and atomic publication of a complete digest."""
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
import json
from uuid import uuid4

from quant_trader.storage import database
from .models import Notification


def split_notice(notice, limit=1024):
    remaining, bodies = notice.body, []
    while len(remaining) > limit:
        # Keep newline/IPO separators with the preceding part so concatenation
        # exactly recovers the original text, even for unusually long names.
        end = max(remaining.rfind(c, 0, limit) for c in "\n，") + 1 or limit
        bodies.append(remaining[:end])
        remaining = remaining[end:]
    bodies.append(remaining)
    if len(bodies) == 1: return (notice,)
    return tuple(replace(notice,
                         event_id=notice.event_id if index == 0 else f"{notice.event_id}:{index + 1:06d}",
                         title=f"{notice.title} ({index + 1}/{len(bodies)})", body=body,
                         attachment_path=notice.attachment_path if index == 0 else None)
                 for index, body in enumerate(bodies))


def publish(service, notice):
    parts = split_notice(notice)
    return service.publish(notice) if len(parts) == 1 else service.publish(parts[0], related=parts[1:])


def rows(store, event_id):
    with store.connection() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT * FROM deliveries WHERE event_id=? OR event_id LIKE ? ORDER BY event_id,channel",
            (event_id, event_id + ":%"))]


def until_midnight(local, minimum=0):
    """Expire after one hour or at the next local midnight, whichever comes first."""
    midnight = datetime.combine(local.date() + timedelta(days=1), time.min, local.tzinfo)
    return min(3600, max(minimum, midnight.timestamp() - local.timestamp()))


@dataclass(frozen=True)
class DailyNotice:
    name: str
    title: str
    category: str = "general"
    retention_seconds: int | None = None

    def create(self, local, manual_id=None, *, ttl=3600):
        identity = [self.name, local.date().isoformat()] if manual_id is None else [self.name, "manual", manual_id]
        notice = Notification.create(identity, self.title, "", ttl=ttl, now=local.timestamp(), category=self.category)
        return replace(notice, retention_seconds=self.retention_seconds)

    def queue_text(self, settings, service, render, clock, *, force=False, manual=False, error=RuntimeError):
        start = clock()
        if manual:
            body = render(start)
            notice = self.create(clock(), uuid4().hex)
            return enqueue(service, replace(notice, body=body), error)

        if not settings.enabled:
            return "disabled", None
        if not settings.has_content:
            return "empty", None
        local = start.astimezone(settings.timezone)
        if not force and local.time() < settings.send_time:
            return "not_due", None
        notice = self.create(local, ttl=until_midnight(local))
        if service.store.contains(notice.event_id):
            return "already_queued", notice

        body = render(start)
        finished = clock().astimezone(settings.timezone)
        if finished.date() != local.date():
            return "date_changed", None
        notice = self.create(finished, ttl=until_midnight(finished))
        return enqueue(service, replace(notice, body=body), error)


def enqueue(service, notice, error=RuntimeError):
    if publish(service, notice):
        return "queued", notice
    if service.store.contains(notice.event_id):
        return "already_queued", notice
    raise error(f"{notice.title}写入失败，尚未标记当日已发送")


def latest(path, title):
    """Read all parts of the last message without creating a queue or opening a sender."""
    if not path.exists(): return None
    with database(path, readonly=True, timeout=1) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT event_id FROM notifications ORDER BY created_at DESC, event_id LIMIT 1").fetchone()
        if not row: return None
        root = row[0].split(":", 1)[0]
        params = (root, root + ":%")
        where = " WHERE event_id=? OR event_id LIKE ? ORDER BY event_id"
        parts = [Notification(**json.loads(r[0])) for r in db.execute("SELECT payload FROM notifications" + where, params)]
        deliveries = db.execute("SELECT channel,status,error FROM deliveries" + where, params).fetchall()
    if len(parts) == 1: return parts[0], deliveries
    return replace(parts[0], title=title, body="".join(part.body for part in parts)), deliveries


def print_latest(path, title):
    entry = latest(path, title)
    if not entry: return print(f"尚未生成{title}。")
    print(entry[0].body, json.dumps(entry[1], ensure_ascii=False), sep="\n")
