from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from quant_trader.notifications import digest_delivery
from quant_trader.notifications.daily_digest import latest
from quant_trader.notifications.models import DeliveryError, Notification
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store


class DigestDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "notices.sqlite3"
        self.channel = Mock()
        self.channel.send.return_value = "receipt"
        self.service = NotificationService(Store(self.path), {"test": self.channel})
        self.service.report = Mock()
        self.notice = Notification("digest-id", "每日通知", "BTC：12345\nipo：" + "HK-申购-公司，" * 200, 100, 3700)

    def test_split_is_lossless_bounded_and_stable(self):
        parts = digest_delivery.split_notice(self.notice)
        self.assertGreater(len(parts), 1)
        self.assertEqual("".join(p.body for p in parts), self.notice.body)
        self.assertEqual(parts, digest_delivery.split_notice(self.notice))
        self.assertTrue(all(len(p.body) <= 1024 for p in parts))
        self.assertEqual(parts[0].event_id, self.notice.event_id)
        self.assertEqual(len({p.event_id for p in parts}), len(parts))

    def test_batch_rolls_back_if_later_part_insert_fails(self):
        with self.service.store.connection() as connection:
            connection.execute("""CREATE TRIGGER reject_part BEFORE INSERT ON notifications
                                  WHEN NEW.event_id LIKE '%:%'
                                  BEGIN SELECT RAISE(ABORT, 'test disk failure'); END;""")
        self.assertFalse(digest_delivery.publish(self.service, self.notice))
        self.assertEqual(self.service.store.rows(), [])
        self.assertIsNone(latest(self.path))

    def test_capacity_counts_all_parts_before_enqueue(self):
        self.service.store.capacity = 1
        self.assertFalse(digest_delivery.publish(self.service, self.notice))
        self.assertEqual(self.service.store.rows(), [])

    def test_restart_retries_only_pending_parts_and_reassembles_full_body(self):
        self.assertTrue(digest_delivery.publish(self.service, self.notice))
        self.assertFalse(digest_delivery.publish(self.service, self.notice))
        parts = digest_delivery.split_notice(self.notice)
        self.service.process_once("test", now=101)
        self.channel.send.side_effect = DeliveryError("network_error", retryable=True)
        self.service.process_once("test", now=101)
        self.channel.send.side_effect = None
        resumed = NotificationService(Store(self.path), {"test": self.channel})
        while resumed.process_once("test", now=110):
            pass
        self.assertTrue(all(r["status"] == "accepted" for r in digest_delivery.rows(resumed.store, self.notice.event_id)))
        sent = [call.args[0].event_id for call in self.channel.send.call_args_list]
        self.assertEqual(sent.count(parts[0].event_id), 1)
        self.assertEqual(sent.count(parts[1].event_id), 2)
        self.assertEqual(latest(self.path)[0].body, self.notice.body)


if __name__ == "__main__":
    unittest.main()
