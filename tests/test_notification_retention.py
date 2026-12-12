from support import Case
import json
from unittest.mock import Mock, patch

import requests

from quant_trader.notifications.config import build_service
from quant_trader.notifications.models import Notification


class RetentionTests(Case):
    def setUp(self):
        super().setUp()
        self.config = self.root / "setting.toml"
        self.config.write_text('[notifications.retention_seconds]\nerror=86400\nalert=86400\n')
        self.credentials = dict(token="test", user="test", device="phone")
        self.transport = Mock()
        self.transport.post.return_value.status_code = 200
        self.transport.post.return_value.json.return_value = {"status": 1, "request": "receipt"}
        self.service = self.build()

    def build(self):
        with patch("quant_trader.notifications.config.load_settings", return_value=self.credentials), \
             patch("quant_trader.notifications.channels.pushover.requests.Session", return_value=self.transport):
            service = build_service(self.root / "notifications.sqlite3", self.config)
        service.logger = Mock()
        service.report = Mock()
        self.addCleanup(service.close)
        return service

    def test_full_retention_after_queue_delay_retry_and_restart(self):
        notice = Notification.create(["alert"], "test", "test", now=100, category="alert", ttl=90)
        self.assertTrue(self.service.publish(notice))
        self.transport.post.side_effect = requests.Timeout()
        self.service.process_once("pushover", now=160)
        self.transport.post.side_effect = None
        resumed = self.build()
        resumed.process_once("pushover", now=170)
        payloads = [call.kwargs["data"] for call in self.transport.post.call_args_list]
        self.assertEqual([(p["ttl"], p["timestamp"]) for p in payloads], [(86400, 100)] * 2)
        self.assertEqual(resumed.store.rows()[0]["status"], "accepted")
        with resumed.store.connection() as db:
            row = db.execute("SELECT expires_at,payload FROM notifications").fetchone()
        self.assertEqual(row["expires_at"], 190)
        self.assertEqual(json.loads(row["payload"])["category"], "alert")
        self.assertIsNone(json.loads(row["payload"])["retention_seconds"])
        # Mobile expiry never changes the existing 14-day local cleanup cutoff.
        resumed.store.cleanup(170 + 86400 - 14 * 86400)
        self.assertEqual(len(resumed.store.rows()), 1)
