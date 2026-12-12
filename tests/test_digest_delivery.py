from support import Case, notice_service

from quant_trader.notifications import digest_delivery
from quant_trader.notifications.daily_digest import latest
from quant_trader.notifications.models import DeliveryError, Notification
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store


class DigestDeliveryTest(Case):
    def setUp(self):
        super().setUp()
        self.path = self.root / "notices.sqlite3"
        self.service = notice_service(self.path)
        self.channel = self.service.channels["test"]
        self.notice = Notification("digest-id", "每日通知", "BTC：12345\nipo：" + "HK-申购-公司，" * 200, 100, 3700)

    def test_batch_rolls_back_if_later_part_insert_fails(self):
        with self.service.store.connection() as connection:
            connection.execute("""CREATE TRIGGER reject_part BEFORE INSERT ON notifications
                                  WHEN NEW.event_id LIKE '%:%'
                                  BEGIN SELECT RAISE(ABORT, 'test disk failure'); END;""")
        self.assertFalse(digest_delivery.publish(self.service, self.notice))
        self.assertEqual(self.service.store.rows(), [])
        self.assertIsNone(latest(self.path))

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
