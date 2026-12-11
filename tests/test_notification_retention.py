from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests

from quant_trader.notifications.config import Settings, build_service, load_retention
from quant_trader.notifications.digest_delivery import publish, split_notice
from quant_trader.notifications.models import Notification


class RetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "configs/local/arbitrage.toml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text('[notifications.retention_seconds]\nerror=86400\nalert=86400\n')
        self.settings = Settings(self.root / "notifications.sqlite3", "paper", 300,
                                 dict(token="test", user="test", device="phone"))
        self.transport = Mock()
        self.transport.post.return_value.status_code = 200
        self.transport.post.return_value.json.return_value = {"status": 1, "request": "receipt"}
        self.service = self.build()

    def build(self):
        with patch("quant_trader.notifications.config.ROOT", self.root), \
             patch("quant_trader.notifications.channels.pushover.requests.Session", return_value=self.transport):
            service = build_service(self.settings)
        service.logger = Mock()
        service.report = Mock()
        self.addCleanup(service.close)
        return service

    def notice(self, category="alert", **kwargs):
        return Notification.create([category], "test", "test", now=100, category=category, **kwargs)

    def payloads(self):
        return [call.kwargs["data"] for call in self.transport.post.call_args_list]

    def test_full_retention_after_queue_delay_retry_and_restart(self):
        notice = self.notice(ttl=90)
        self.assertTrue(self.service.publish(notice))
        self.transport.post.side_effect = requests.Timeout()
        self.service.process_once("pushover", now=160)
        self.transport.post.side_effect = None
        resumed = self.build()
        resumed.process_once("pushover", now=170)
        self.assertEqual([p["ttl"] for p in self.payloads()], [86400, 86400])
        self.assertTrue(all(p["timestamp"] == 100 for p in self.payloads()))
        self.assertEqual(resumed.store.rows()[0]["status"], "accepted")
        with resumed.store.connection() as db:
            row = db.execute("SELECT expires_at,payload FROM notifications").fetchone()
        self.assertEqual(row["expires_at"], 190)
        self.assertEqual(json.loads(row["payload"])["category"], "alert")
        self.assertIsNone(json.loads(row["payload"])["retention_seconds"])
        # Mobile expiry never changes the existing 14-day local cleanup cutoff.
        resumed.store.cleanup(170 + 86400 - 14 * 86400)
        self.assertEqual(len(resumed.store.rows()), 1)

    def test_queue_expiry_still_prevents_sending(self):
        self.service.publish(self.notice(ttl=90))
        self.assertFalse(self.service.process_once("pushover", now=190))
        self.transport.post.assert_not_called()
        self.assertEqual(self.service.store.rows()[0]["status"], "expired")

    def test_new_category_and_long_term_policy_need_only_config(self):
        self.config.write_text('[notifications.retention_seconds]\nstatus_update=7200\nalert=0\n')
        service = self.build()
        for category in ("status_update", "alert", "unconfigured"):
            service.publish(self.notice(category))
            service.process_once("pushover", now=101)
        self.assertEqual(self.payloads()[0]["ttl"], 7200)
        self.assertNotIn("ttl", self.payloads()[1])
        self.assertNotIn("ttl", self.payloads()[2])

    def test_each_error_part_gets_its_own_retention(self):
        notice = replace(self.notice("error"), body="error\n" * 500)
        self.assertTrue(publish(self.service, notice))
        while self.service.process_once("pushover", now=101):
            pass
        self.assertEqual(len(self.payloads()), len(split_notice(notice)))
        self.assertGreater(len(self.payloads()), 1)
        self.assertTrue(all(p["ttl"] == 86400 for p in self.payloads()))

    def test_legacy_payload_without_category_remains_readable(self):
        notice = self.notice()
        self.service.publish(notice)
        old_payload = json.loads(notice.to_json())
        del old_payload["category"], old_payload["retention_seconds"]
        with self.service.store.connection() as db:
            db.execute("UPDATE notifications SET payload=?", (json.dumps(old_payload),))
        self.service.process_once("pushover", now=101)
        self.assertEqual(self.service.store.rows()[0]["status"], "accepted")
        self.assertNotIn("ttl", self.payloads()[0])

    def test_emergency_priority_cannot_silently_ignore_retention(self):
        self.service.publish(self.notice(priority=2))
        self.service.process_once("pushover", now=101)
        self.transport.post.assert_not_called()
        row = self.service.store.rows()[0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error"], "pushover_emergency_retention_unsupported")

    def test_missing_config_and_invalid_values(self):
        self.assertEqual(load_retention(self.root / "missing.toml"), {})
        self.config.write_text('[basis]\nresidual_tolerance_usd="0.01"\n')
        self.assertEqual(load_retention(self.config), {})
        for value in ('-1', '1.5', 'true', '"86400"', '[]'):
            with self.subTest(value=value):
                self.config.write_text(f'[notifications.retention_seconds]\nalert={value}\n')
                with self.assertRaises(ValueError):
                    build_service(self.settings, retention_path=self.config)
        self.config.write_text('[notifications]\nretention_seconds=86400\n')
        with self.assertRaises(ValueError):
            load_retention(self.config)


if __name__ == "__main__":
    unittest.main()
