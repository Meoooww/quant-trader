"""Independent Notes selection, daily deduplication and durable mobile expiry."""
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from io import StringIO
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests

from support import Case, notice_service
from quant_trader.data import mac_notes as source
from quant_trader.notifications import mac_notes as notes
from quant_trader.notifications.channels.pushover import PushoverChannel
from quant_trader.notifications.digest_config import load_digest
from quant_trader.notifications.service import NotificationService
from quant_trader.notifications.store import Store
from quant_trader.runtime_paths import RuntimePaths
from quant_trader.settings import DIGEST_CONFIG


NOW = datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)
SETTINGS = notes.Settings(True, time(11), ZoneInfo("Asia/Shanghai"), note_name="pushover")


class NotesTest(Case):
    def setUp(self):
        super().setUp()
        self.path = self.root / "notes.sqlite3"
        self.service = notice_service(self.path, ("pushover",))
        self.reader = Mock(return_value="资金安排\n\n账户 A：100\n账户 B：200")

    def test_independent_config_and_strict_validation(self):
        config = self.root / "daily-digest.toml"
        daily = 'enabled=false\nsend_time="08:00"\ntimezone="Asia/Shanghai"\n'
        specific = '[mac_notes]\nenabled=true\nnote_name="pushover"\nsend_time="11:00"\nretention_seconds=60\n'
        config.write_text(daily + specific)
        self.assertFalse(load_digest(config).enabled)
        parsed = notes.load_settings(config)
        self.assertTrue(parsed.enabled)
        self.assertEqual((parsed.send_time, parsed.retention_seconds), (time(11), 60))
        # Each job validates its own section; a malformed Notes setting cannot stop market notices.
        for bad in ('retention_seconds=-1', 'retention_seconds=true', 'retention_seconds="60"',
                    'send_time="8:00"', 'send_time="24:00"', 'enabled="true"',
                    'enabled=true', 'note_name=9', 'unexpected=1',
                    'note_name="x"\nnote_id="y"'):
            config.write_text(daily + '[mac_notes]\n' + bad)
            load_digest(config)
            with self.subTest(bad=bad), self.assertRaises((ValueError, KeyError)):
                notes.load_settings(config)
        config.write_text('[mac_notes]\nenabled=false\nretention_seconds=0')
        self.assertEqual(notes.load_settings(config).retention_seconds, 0)

    def test_cli_and_service_use_independent_job_with_daily_config_file(self):
        from quant_trader.cli import main
        from quant_trader.monitoring.services import specification
        with patch("sys.argv", ["quant-trader", "mac-notes", "status"]), patch.object(notes, "run", return_value=0) as run:
            self.assertEqual(main(), 0)
        self.assertEqual(run.call_args.args[0].config, DIGEST_CONFIG)
        spec = specification("mac-notes", SimpleNamespace(config=DIGEST_CONFIG))
        self.assertEqual(spec["Label"], "local.quant-trader.mac-notes")
        self.assertEqual(spec["ProgramArguments"][-4:], ["mac-notes", "watch", "--config", str(DIGEST_CONFIG)])

    def test_read_uses_arguments_and_rejects_errors_before_publication(self):
        target = replace(SETTINGS, note_name='x" & do shell script "oops')
        with patch.object(source.sys, "platform", "darwin"), patch.object(source.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="Title\r\n\r\n100 & 200\n", stderr="")
            self.assertEqual(source.read_note(target), "Title\n\n100 & 200")
            command = run.call_args.args[0]
            self.assertIn(target.note_name, command)
            self.assertNotIn(target.note_name, command[2])
            for error, message in (("MAC_NOTES_NOT_FOUND", "找不到"), ("MAC_NOTES_AMBIGUOUS", "不唯一"),
                                   ("MAC_NOTES_LOCKED", "密码"), ("-1743", "权限")):
                run.return_value = SimpleNamespace(returncode=1, stdout="", stderr=error)
                with self.assertRaisesRegex(ValueError, message):
                    source.read_note(SETTINGS)
            run.side_effect = subprocess.TimeoutExpired("osascript", 30)
            with self.assertRaisesRegex(ValueError, "超时"):
                source.read_note(SETTINGS)

    def test_daily_timing_deduplication_and_restart(self):
        def queue(config=SETTINGS, now=NOW):
            return notes.queue_note(config, self.service, now, reader=self.reader)
        self.assertEqual(queue(now=NOW - timedelta(seconds=1))[0], "not_due")
        self.assertEqual(queue(config=replace(SETTINGS, enabled=False))[0], "disabled")
        self.reader.assert_not_called()
        state, first = queue()
        self.assertEqual(state, "queued")
        self.assertEqual((first.title, first.category, first.body),
                         ("mac备忘录", "mac_notes", self.reader.return_value))
        resumed = notice_service(self.path, ("pushover",))
        # Changing the target or time does not create a second automatic notice that day.
        self.assertEqual(notes.queue_note(replace(SETTINGS, note_name="other"), resumed, NOW,
                                          reader=self.reader)[0], "already_queued")
        self.reader.assert_called_once()
        self.assertEqual(queue(now=NOW + timedelta(days=1))[0], "queued")

    def test_read_failure_and_atomic_split_failure_leave_day_retryable(self):
        self.reader.side_effect = ValueError("locked")
        with self.assertRaisesRegex(ValueError, "locked"):
            notes.queue_note(SETTINGS, self.service, NOW, reader=self.reader)
        self.assertEqual(self.service.store.rows(), [])
        self.reader.side_effect = None
        self.reader.return_value = "资金安排\n" * 600
        with self.service.store.connection() as db:
            db.execute("""CREATE TRIGGER reject_tail BEFORE INSERT ON notifications
                          WHEN NEW.event_id LIKE '%:%' BEGIN SELECT RAISE(ABORT,'no'); END""")
        with self.assertRaisesRegex(ValueError, "写入失败"):
            notes.queue_note(SETTINGS, self.service, NOW, reader=self.reader)
        self.assertEqual(self.service.store.rows(), [])
        with self.service.store.connection() as db:
            db.execute("DROP TRIGGER reject_tail")
        self.assertEqual(notes.queue_note(SETTINGS, self.service, NOW, reader=self.reader)[0], "queued")
        with self.service.store.connection() as db:
            payloads = [json.loads(r[0]) for r in db.execute("SELECT payload FROM notifications ORDER BY event_id")]
        self.assertEqual("".join(p["body"] for p in payloads), self.reader.return_value)
        self.assertTrue(all(p["retention_seconds"] == 86400 for p in payloads))

    def test_midnight_discards_generation_and_old_queue_expires(self):
        start = NOW.replace(hour=15, minute=59, second=59)
        with patch.object(notes, "datetime") as clock:
            clock.now.side_effect = [start, start + timedelta(seconds=2)]
            clock.combine = datetime.combine
            self.assertEqual(notes.queue_note(SETTINGS, self.service, reader=self.reader)[0], "date_changed")
        self.assertEqual(self.service.store.rows(), [])
        _, notice = notes.queue_note(SETTINGS, self.service, start, reader=self.reader)
        self.assertEqual(notice.expires_at, start.timestamp() + 1)
        self.assertFalse(self.service.process_once("pushover", now=start.timestamp() + 2))
        self.service.channels["pushover"].send.assert_not_called()

    def test_mobile_expiry_survives_restart_and_is_independent_of_queue_deadline(self):
        transport = Mock()
        transport.post.return_value.status_code = 200
        transport.post.return_value.json.return_value = {"status": 1, "request": "ok"}
        for seconds in (86400, 0):
            with self.subTest(seconds=seconds):
                service = NotificationService(Store(self.root / f"{seconds}.sqlite3"),
                    {"pushover": PushoverChannel("test", "test", "phone", transport=transport)},
                    retention={"mac_notes": 99})
                service.logger = Mock()
                config = replace(SETTINGS, retention_seconds=seconds)
                _, notice = notes.queue_note(config, service, NOW, reader=self.reader)
                self.assertEqual(notice.expires_at - notice.created_at, 3600)
                transport.post.side_effect = requests.Timeout()
                service.process_once("pushover", now=NOW.timestamp() + 30)
                resumed = NotificationService(Store(service.store.path), service.channels, retention={"mac_notes": 33})
                resumed.logger = Mock()
                transport.post.side_effect = None
                resumed.process_once("pushover", now=NOW.timestamp() + 40)
                payload = transport.post.call_args.kwargs["data"]
                self.assertEqual(payload.get("ttl"), seconds or None)
                self.assertEqual(resumed.store.rows()[0]["status"], "accepted")

    def test_manual_send_bypasses_schedule_without_consuming_automatic_slot(self):
        args = SimpleNamespace(action="send")
        with patch.object(notes, "read_note", self.reader):
            a = notes.perform(replace(SETTINGS, enabled=False), self.service, args)[1]
            b = notes.perform(replace(SETTINGS, enabled=False), self.service, args)[1]
        self.assertNotEqual(a.event_id, b.event_id)
        self.assertEqual(a.body, self.reader.return_value)
        self.assertEqual(notes.queue_note(SETTINGS, self.service, NOW, reader=self.reader)[0], "queued")

    def test_status_is_read_only_and_reassembles_full_body(self):
        paths = RuntimePaths(self.root / "var")
        with patch.object(notes, "PATHS", paths), redirect_stdout(StringIO()) as out:
            notes.status()
            self.assertFalse(paths.var.exists())
            service = notice_service(paths.notices("mac-notes"), ("pushover",))
            self.reader.return_value = "<正文>\n" * 600
            notes.queue_note(SETTINGS, service, NOW, reader=self.reader)
            notes.status()
        self.assertIn(self.reader.return_value, out.getvalue())
