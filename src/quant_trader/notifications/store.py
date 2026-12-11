from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3

from .models import Notification


class Store:
    def __init__(self, path, capacity=1000):
        self.path = Path(path)
        self.capacity = capacity
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS notifications (
                    event_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    event_id TEXT NOT NULL REFERENCES notifications(event_id) ON DELETE CASCADE,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    receipt TEXT,
                    error TEXT,
                    PRIMARY KEY (event_id, channel)
                );
                CREATE INDEX IF NOT EXISTS deliveries_due
                ON deliveries(channel, status, next_attempt);
            """)

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.path, timeout=0.05)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def enqueue(self, notification, channels, *, related=()):
        notifications = (notification, *related)
        channels = tuple(channels)
        if not channels:
            raise ValueError("No notification channels")
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM notifications WHERE event_id=?",
                                  (notification.event_id,)).fetchone():
                return False
            count = connection.execute(
                "SELECT COUNT(*) FROM deliveries WHERE status IN ('pending', 'failed')"
            ).fetchone()[0]
            if count + len(channels) * len(notifications) > self.capacity:
                raise RuntimeError("Notification capacity exceeded")
            for item in notifications:
                connection.execute("INSERT INTO notifications VALUES (?, ?, ?, ?)",
                                   (item.event_id, item.to_json(), item.created_at, item.expires_at))
                connection.executemany(
                    "INSERT INTO deliveries(event_id, channel, next_attempt, updated_at) VALUES (?, ?, ?, ?)",
                    [(item.event_id, channel, item.created_at, item.created_at) for channel in channels])
        return True

    def claim(self, channel, now, max_attempts):
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                UPDATE deliveries SET status='expired', updated_at=?, error='expired'
                WHERE channel=? AND status='pending' AND event_id IN
                (SELECT event_id FROM notifications WHERE expires_at<=?)
            """, (now, channel, now))
            connection.execute("""
                UPDATE deliveries SET status='failed', updated_at=?, error='attempts_exhausted'
                WHERE channel=? AND status='pending' AND attempts>=?
            """, (now, channel, max_attempts))
            row = connection.execute("""
                SELECT payload, attempts FROM deliveries JOIN notifications USING(event_id)
                WHERE channel=? AND status='pending' AND next_attempt<=?
                ORDER BY created_at, notifications.rowid LIMIT 1
            """, (channel, now)).fetchone()
            if row is None:
                return None
            notification = Notification(**json.loads(row["payload"]))
            attempts = row["attempts"] + 1
            connection.execute("""
                UPDATE deliveries SET attempts=?, updated_at=? WHERE event_id=? AND channel=?
            """, (attempts, now, notification.event_id, channel))
            return notification, attempts

    def finish(self, event_id, channel, status, now, error=None, receipt=None, delay=0):
        with self.connection() as connection:
            connection.execute("""
                UPDATE deliveries SET status=?, updated_at=?, next_attempt=?, error=?, receipt=?
                WHERE event_id=? AND channel=?
            """, (status, now, now + delay, error, receipt, event_id, channel))

    def rows(self, event_id=None):
        with self.connection() as connection:
            query = "SELECT * FROM deliveries"
            params = ()
            if event_id:
                query += " WHERE event_id=?"
                params = (event_id,)
            return [dict(row) for row in connection.execute(query + " ORDER BY updated_at DESC", params)]

    def cleanup(self, cutoff):
        with self.connection() as connection:
            connection.execute("""
                DELETE FROM notifications WHERE expires_at<? AND NOT EXISTS (
                    SELECT 1 FROM deliveries WHERE deliveries.event_id=notifications.event_id
                    AND (status NOT IN ('accepted', 'expired') OR updated_at>=?)
                )
            """, (cutoff, cutoff))
