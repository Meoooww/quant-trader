from support import Case, notice_service
from unittest.mock import Mock
import requests
from quant_trader.notifications.channels.pushover import PushoverChannel

from quant_trader.notifications.models import DeliveryError, Notification
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store


class NotificationsTest(Case):
    def test_pushover_network_failure_logs_exception_types_without_details(self):
        transport = Mock()
        error = requests.exceptions.ProxyError("secret proxy detail")
        error.__cause__ = requests.exceptions.ConnectTimeout("secret connection detail")
        transport.post.side_effect = error
        channel = PushoverChannel("token", "user", "device", transport=transport)
        try:
            with self.assertLogs("quant-trader", level="WARNING") as captured:
                with self.assertRaises(DeliveryError) as raised:
                    channel.send(Notification.create(["test", "network"], "title", "body"))
            self.assertEqual(raised.exception.code, "network_error")
            self.assertTrue(raised.exception.retryable)
            output = "\n".join(captured.output)
            self.assertIn("ProxyError->ConnectTimeout", output)
            self.assertNotIn("secret", output)
        finally:
            channel.close()

    def test_pushover_explicit_proxy_overrides_environment(self):
        session = requests.Session()
        channel = PushoverChannel("token", "user", "device", transport=session, proxy="http://127.0.0.1:7890")
        self.assertFalse(session.trust_env)
        self.assertEqual(session.proxies, {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
        channel.close()

    def setUp(self):
        super().setUp()
        self.path = self.root / "notifications.sqlite3"
        self.service = notice_service(self.path, ("pushover", "secondary"))
        self.store, self.channels = self.service.store, self.service.channels
        self.notice = Notification.create(["test", "one"], "模拟成交", "买入 1/1", now=100)

    def test_duplicate_is_durable_and_channels_recover_separately(self):
        self.assertTrue(self.service.publish(self.notice))
        self.assertFalse(self.service.publish(self.notice))
        self.service.process_once("pushover", now=101)
        reopened = Store(self.path)
        recovered = NotificationService(reopened, self.channels)
        self.assertFalse(recovered.publish(self.notice))
        self.assertFalse(recovered.process_once("pushover", now=102))
        self.assertTrue(recovered.process_once("secondary", now=102))
        self.assertEqual([row["status"] for row in reopened.rows()], ["accepted", "accepted"])
        self.channels["pushover"].send.assert_called_once()
        self.channels["secondary"].send.assert_called_once()

    def test_temporary_failure_only_retries_failed_channel(self):
        self.service.publish(self.notice)
        self.channels["secondary"].send.side_effect = [DeliveryError("network", True), "receipt"]
        self.service.process_once("secondary", now=101)
        self.service.process_once("pushover", now=101)
        self.assertFalse(self.service.process_once("secondary", now=105))
        self.assertTrue(self.service.process_once("secondary", now=106))
        self.assertEqual(self.channels["secondary"].send.call_count, 2)
        self.channels["pushover"].send.assert_called_once()

    def test_expired_notification_is_not_sent(self):
        self.service.publish(self.notice)
        self.assertFalse(self.service.process_once("secondary", now=401))
        self.channels["secondary"].send.assert_not_called()
        self.assertEqual(next(row for row in self.store.rows() if row["channel"] == "secondary")["status"], "expired")

    def test_event_and_both_channels_are_saved_atomically(self):
        with self.store.connection() as connection:
            connection.execute("""
                CREATE TRIGGER reject_secondary BEFORE INSERT ON deliveries
                WHEN NEW.channel='secondary'
                BEGIN SELECT RAISE(ABORT, 'test disk failure'); END;
            """)
        self.assertFalse(self.service.publish(self.notice))
        self.assertEqual(self.store.rows(), [])
        with self.store.connection() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM notifications").fetchone()[0], 0)

    def test_only_one_worker_owns_database(self):
        self.service.start()
        other = NotificationService(Store(self.path), {"secondary": Mock()})
        try:
            with self.assertRaises(RuntimeError):
                other.start()
        finally:
            other.close()
            self.service.close()
