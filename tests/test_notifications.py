from pathlib import Path
import logging
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from quant_trader.notifications.channels.pushover import PushoverChannel
from quant_trader.notifications.commands import run
from quant_trader.notifications.config import build_service, load_settings
from quant_trader.notifications.models import DeliveryError, Notification
from quant_trader.notifications.orders import OrderNotifications
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store


class NotificationsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "notifications.sqlite3"
        self.store = Store(self.path)
        self.channels = {"pushover": Mock(), "secondary": Mock()}
        for channel in self.channels.values():
            channel.send.return_value = "receipt"
        self.service = NotificationService(self.store, self.channels)
        self.service.logger = Mock(spec=logging.Logger)
        self.service.report = Mock()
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

    def test_permanent_failure_and_retry_limit(self):
        self.service.publish(self.notice)
        self.channels["pushover"].send.side_effect = DeliveryError("bad_token")
        self.channels["secondary"].send.side_effect = DeliveryError("network", True)
        self.service.max_attempts = 2
        self.service.process_once("pushover", now=101)
        self.service.process_once("secondary", now=101)
        self.service.process_once("secondary", now=106)
        self.assertFalse(self.service.process_once("secondary", now=120))
        self.assertTrue(all(row["status"] == "failed" for row in self.store.rows()))

    def test_crash_after_claim_counts_attempt_on_restart(self):
        self.service.publish(self.notice)
        self.store.claim("secondary", 101, 1)
        recovered = NotificationService(Store(self.path), self.channels, max_attempts=1)
        self.assertFalse(recovered.process_once("secondary", now=102))
        self.channels["secondary"].send.assert_not_called()

    def test_capacity_and_storage_errors_are_visible(self):
        self.store.capacity = 1
        self.assertFalse(self.service.publish(self.notice))
        self.assertEqual(self.store.rows(), [])
        self.service.report.assert_called_once()
        with patch.object(self.store, "enqueue", side_effect=sqlite3.OperationalError("locked")):
            self.assertFalse(self.service.publish(self.notice))
        self.assertEqual(self.service.report.call_count, 2)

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

    def test_cli_queues_test_for_running_worker(self):
        args = SimpleNamespace(notification_config=None, notify_status=False, notify_test=True,
                               sample_id="shared-worker", wait=3)
        local_channel = Mock()
        cli_service = NotificationService(Store(self.path), {"pushover": local_channel})
        self.service.start()
        self.addCleanup(self.service.close)
        with patch("quant_trader.notifications.commands.load_settings",
                   return_value=SimpleNamespace(database=self.path, ttl=300)), \
             patch("quant_trader.notifications.commands.build_service", return_value=cli_service):
            self.assertEqual(run(args), 0)
        self.channels["pushover"].send.assert_called_once()
        local_channel.send.assert_not_called()
        self.assertEqual([row["status"] for row in self.store.rows()], ["accepted"])

    def test_slow_channel_does_not_block_other_channel(self):
        started = threading.Event()
        release = threading.Event()
        sent = threading.Event()

        def slow_send(notification):
            started.set()
            release.wait(3)
            return "slow"

        self.channels["secondary"].send.side_effect = slow_send
        self.channels["pushover"].send.side_effect = lambda notification: sent.set() or "fast"
        self.service.publish(Notification.create(["parallel"], "test", "test"))
        self.service.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertTrue(sent.wait(2))
        finally:
            release.set()
            self.service.close()

    def test_cleanup_preserves_failed_and_pending_tasks(self):
        self.service.publish(self.notice)
        self.store.finish(self.notice.event_id, "secondary", "failed", 101)
        self.store.cleanup(1000)
        self.assertEqual(len(self.store.rows()), 2)
        self.store.finish(self.notice.event_id, "secondary", "accepted", 102)
        self.store.finish(self.notice.event_id, "pushover", "expired", 102)
        self.store.cleanup(1000)
        self.assertEqual(self.store.rows(), [])

    def test_order_changes_and_accounts_have_distinct_ids(self):
        sink = Mock()
        adapter = OrderNotifications(sink, "account-one")
        order = SimpleNamespace(gateway_name="FUTU_PAPER", status=SimpleNamespace(name="SUBMITTING"),
                                vt_orderid="FUTU_PAPER.123", vt_symbol="NVDA.SMART",
                                direction=SimpleNamespace(value="买入"), traded=0, volume=1)
        event = SimpleNamespace(data=order)
        adapter.on_order(event)
        sink.publish.assert_not_called()
        order.status.name = "PARTTRADED"
        order.traded = 0.5
        adapter.on_order(event)
        partial = sink.publish.call_args.args[0]
        adapter.on_order(event)
        self.assertEqual(partial.event_id, sink.publish.call_args.args[0].event_id)
        order.status.name = "ALLTRADED"
        order.traded = 1
        adapter.on_order(event)
        filled = sink.publish.call_args.args[0]
        self.assertNotEqual(partial.event_id, filled.event_id)
        OrderNotifications(sink, "account-two").on_order(event)
        self.assertNotEqual(filled.event_id, sink.publish.call_args.args[0].event_id)

    def test_pushover_errors_do_not_expose_credentials(self):
        transport = Mock()
        channel = PushoverChannel("secret", "secret", "phone", transport)
        transport.post.return_value = Mock(status_code=200)
        transport.post.return_value.json.return_value = {"status": 1, "request": "request-id"}
        self.assertEqual(channel.send(self.notice), "request-id")
        self.assertEqual(transport.post.call_args.kwargs["data"]["device"], "phone")
        self.assertNotIn("ttl", transport.post.call_args.kwargs["data"])
        for status, retryable in ((400, False), (429, False), (503, True)):
            transport.post.return_value.status_code = status
            with self.assertRaises(DeliveryError) as result:
                channel.send(self.notice)
            self.assertEqual(result.exception.retryable, retryable)
            self.assertNotIn("secret", str(result.exception))

    def test_order_errors_are_categorized_without_changing_queue_ttl(self):
        sink = Mock()
        adapter = OrderNotifications(sink, "paper", ttl=60)
        order = SimpleNamespace(gateway_name="FUTU_PAPER", status=SimpleNamespace(name="REJECTED"),
                                vt_orderid="FUTU_PAPER.123", vt_symbol="NVDA.SMART",
                                direction=SimpleNamespace(value="买入"), traded=0, volume=1)
        adapter.on_order(SimpleNamespace(data=order))
        adapter.on_submit_failed(SimpleNamespace(data=dict(gateway="FUTU_PAPER", attempt_id="1",
            symbol="NVDA", direction="买入", volume=1, reason="failed")))
        self.assertEqual(sink.publish.call_count, 2)
        for call in sink.publish.call_args_list:
            notice = call.args[0]
            self.assertEqual(notice.category, "error")
            self.assertEqual(notice.expires_at - notice.created_at, 60)
            self.assertIsNone(notice.retention_seconds)

    def test_pushover_only_config_creates_single_delivery(self):
        path = Path(self.directory.name) / "config.toml"
        path.write_text('enabled=true\nenvironment="SIMULATE"\ngateway="FUTU_PAPER"\n'
                        'account="paper"\n[pushover]\ntoken="test"\nuser="test"\ndevice="phone"\n')
        with patch("quant_trader.notifications.config.ROOT", Path(self.directory.name)):
            service = build_service(load_settings(path))
        try:
            self.assertTrue(service.publish(self.notice))
            self.assertEqual([row["channel"] for row in service.store.rows()], ["pushover"])
        finally:
            service.close()

    def test_config_disabled_without_secrets_and_rejects_partial_setup(self):
        path = Path(self.directory.name) / "config.toml"
        path.write_text("enabled = false\n")
        self.assertIsNone(load_settings(path))
        path.write_text('enabled = true\nenvironment = "SIMULATE"\ngateway = "FUTU_PAPER"\naccount = "paper-one"\n')
        with self.assertRaises(ValueError):
            load_settings(path)

    def test_notification_cli_never_imports_broker_or_ui(self):
        script = '''
import sys
from unittest.mock import patch
from quant_trader.cli import main
with patch("sys.argv", ["quant-trader", "--notify-test"]), patch("quant_trader.monitoring.runtime_log.setup"), patch("quant_trader.notifications.commands.run", return_value=0):
    try:
        main()
    except SystemExit as result:
        assert result.code == 0
assert "vnpy_futu" not in sys.modules
assert "quant_trader.bootstrap" not in sys.modules
'''
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
