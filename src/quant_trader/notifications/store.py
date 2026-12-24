from quant_trader.storage import database
from pathlib import Path
import json

from .models import Notification


class Store:
    def __init__(self, path, capacity=1000):
        self.path, self.capacity = Path(path), capacity
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS notifications (
                    event_id TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS deliveries (
                    event_id TEXT NOT NULL REFERENCES notifications(event_id) ON DELETE CASCADE,
                    channel TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt REAL NOT NULL, updated_at REAL NOT NULL, receipt TEXT, error TEXT,
                    PRIMARY KEY (event_id, channel));
                CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries(channel, status, next_attempt);
            """)

    def connection(self): return database(self.path, timeout=0.05, rows=True)

    def enqueue(self, notification, channels, *, related=()):
        notifications = (notification, *related)
        channels = tuple(channels)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM notifications WHERE event_id=?", (notification.event_id,)).fetchone():
                return False
            count = db.execute("SELECT COUNT(*) FROM deliveries WHERE status='pending'").fetchone()[0]
            if channels and count + len(channels) * len(notifications) > self.capacity:
                raise RuntimeError("Notification capacity exceeded")
            db.executemany("INSERT INTO notifications VALUES (?,?,?,?)",
                           ((n.event_id, n.to_json(), n.created_at, n.expires_at) for n in notifications))
            db.executemany("INSERT INTO deliveries(event_id,channel,next_attempt,updated_at) VALUES (?,?,?,?)",
                           ((n.event_id, c, n.created_at, n.created_at) for n in notifications for c in channels))
        return True

    def claim(self, channel, now, max_attempts):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE deliveries SET status='expired', updated_at=?, error='expired'
                WHERE channel=? AND status='pending' AND event_id IN
                (SELECT event_id FROM notifications WHERE expires_at<=?)""", (now, channel, now))
            db.execute("""UPDATE deliveries SET status='failed', updated_at=?, error='attempts_exhausted'
                WHERE channel=? AND status='pending' AND attempts>=?""", (now, channel, max_attempts))
            row = db.execute("""SELECT payload, attempts FROM deliveries JOIN notifications USING(event_id)
                WHERE channel=? AND status='pending' AND next_attempt<=?
                ORDER BY created_at, notifications.rowid LIMIT 1""", (channel, now)).fetchone()
            if row is None: return None
            notification, attempts = Notification(**json.loads(row["payload"])), row["attempts"] + 1
            db.execute("UPDATE deliveries SET attempts=?, updated_at=? WHERE event_id=? AND channel=?",
                       (attempts, now, notification.event_id, channel))
            return notification, attempts

    def finish(self, event_id, channel, status, now, error=None, receipt=None, delay=0):
        with self.connection() as db:
            db.execute("""UPDATE deliveries SET status=?, updated_at=?, next_attempt=?, error=?, receipt=?
                WHERE event_id=? AND channel=?""", (status, now, now + delay, error, receipt, event_id, channel))

    def rows(self, event_id=None):
        with self.connection() as db:
            where, params = (" WHERE event_id=?", (event_id,)) if event_id else ("", ())
            sql = "SELECT * FROM deliveries" + where + " ORDER BY updated_at DESC"
            return [dict(row) for row in db.execute(sql, params)]

    def contains(self, event_id):
        with self.connection() as db:
            return db.execute("SELECT 1 FROM notifications WHERE event_id=?", (event_id,)).fetchone() is not None

    def expire(self, now):
        # Destinations removed from config no longer have a worker calling claim.
        with self.connection() as db:
            db.execute("""UPDATE deliveries SET status='expired', updated_at=?, error='expired'
                WHERE status='pending' AND event_id IN
                (SELECT event_id FROM notifications WHERE expires_at<=?)""", (now, now))

    def cleanup(self, cutoff):
        with self.connection() as db:
            db.execute("""DELETE FROM notifications WHERE expires_at<? AND NOT EXISTS (
                    SELECT 1 FROM deliveries WHERE deliveries.event_id=notifications.event_id
                    AND (status NOT IN ('accepted', 'expired') OR updated_at>=?))""", (cutoff, cutoff))
