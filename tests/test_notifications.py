from dataclasses import replace
import json
from support import Case, notice_service
from unittest.mock import MagicMock, Mock, patch
import requests
from urllib.error import URLError
from quant_trader.notifications.channels.pushover import PushoverChannel

from quant_trader.notifications.config import build_service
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

    def test_route_categories_to_independent_home_assistant_destinations(self):
        config = self.root / "setting.toml"
        config.write_text("""
[notifications]
enabled = true
[notifications.channels.trade]
pushover = false
xiaoai = false
[notifications.channels.daily_digest]
pushover = false
xiaoai = true
[notifications.channels.alert]
pushover = true
xiaoai = true
""")
        (self.root / "api.toml").write_text("""
[pushover]
token = "test"
user = "test"
device = "phone"
[homeassistant]
enabled = true
base_url = "http://ha.local"
token = "test-ha"
entity_id = ["notify.speaker_1", "notify.speaker_2"]
""")
        first, second = MagicMock(), MagicMock()
        first.open.return_value.__enter__.return_value.status = 200
        second.open.side_effect = URLError(OSError(65, "no route"))
        with patch("quant_trader.notifications.channels.xiaoai.build_opener", side_effect=[first, second]) as opener, \
             patch("quant_trader.notifications.channels.xiaoai.ProxyHandler") as proxy:
            service = build_service(self.root / "routing.sqlite3", config)
        self.addCleanup(service.close)
        self.assertEqual(opener.call_count, 2)
        self.assertEqual(proxy.call_args_list, [(({},),), (({},),)])

        for category, expected in [
            ("general", {"pushover"}),
            ("trade", set()),
            ("daily_digest", {"xiaoai:notify.speaker_1", "xiaoai:notify.speaker_2"}),
            ("alert", {"pushover", "xiaoai:notify.speaker_1", "xiaoai:notify.speaker_2"}),
        ]:
            notice = replace(self.notice, category=category, event_id=category)
            self.assertTrue(service.publish(notice))
            self.assertTrue(service.store.contains(category))
            self.assertFalse(service.publish(notice))
            self.assertEqual({row["channel"] for row in service.store.rows(category)}, expected)

        one, two = "xiaoai:notify.speaker_1", "xiaoai:notify.speaker_2"
        service.process_once(one, now=101)
        service.process_once(two, now=101)
        statuses = {r["channel"]: r["status"] for r in service.store.rows("daily_digest")}
        self.assertEqual(statuses, {one: "accepted", two: "pending"})
        request = first.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://ha.local/api/services/notify/send_message")
        payload = json.loads(request.data)
        self.assertEqual(payload["entity_id"], "notify.speaker_1")
        self.assertEqual(json.loads(payload["message"]), [self.notice.title + "\n" + self.notice.body])
        self.assertEqual(request.get_header("Authorization"), "Bearer test-ha")
