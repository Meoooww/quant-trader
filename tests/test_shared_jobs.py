"""Lifecycle regressions introduced by sharing daily and IPO service runners."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from quant_trader.cli import main
from quant_trader.execution import cross_spot
from quant_trader.notifications import jobs
from quant_trader.runtime_paths import RuntimePaths
from quant_trader.storage import locked


class SharedJobsTest(unittest.TestCase):
    def test_pending_delivery_does_not_print_acceptance(self):
        service = Mock(lock_file=object())
        output = StringIO()
        with patch.object(jobs.digest_delivery, "rows", return_value=[{"channel": "pushover", "status": "pending", "error": "network_error"}]), redirect_stdout(output):
            self.assertEqual(jobs.wait_delivery(service, Mock(), 0), 1)
        self.assertIn("尚未确认发送成功", output.getvalue())
        self.assertNotIn("accepted", output.getvalue())

    def setUp(self):
        self.stack = self.enterContext(ExitStack())
        self.paths = RuntimePaths(Path(self.enterContext(TemporaryDirectory())))
        self.stack.enter_context(patch.object(jobs, "PATHS", self.paths))
        self.stack.enter_context(patch.object(jobs, "setup", return_value=Mock()))
        self.build = self.stack.enter_context(patch.object(jobs, "build_service", side_effect=ValueError("not enabled")))
        self.stack.enter_context(redirect_stdout(StringIO()))
        self.load = Mock(return_value=SimpleNamespace(enabled=False, has_content=True))
        self.perform = Mock(return_value=0)
        self.args = SimpleNamespace(action="watch", config="unused", wait=1)
        self.folder = self.paths.service("ipo-watch", "main")
        self.folder.mkdir(parents=True)
        self.status = self.folder / "status.json"
        self.status.write_text('{"state":"running"}')

    def run_job(self):
        return jobs.run_job("ipo-watch", self.args, self.load, self.perform, 1)

    def test_competing_worker_does_not_touch_owner_heartbeat_or_signals(self):
        with locked(self.folder / "watch.lock"), patch.object(jobs.signal, "signal") as signals:
            self.assertEqual(self.run_job(), 2)
        self.assertEqual(self.status.read_text(), '{"state":"running"}')
        self.load.assert_not_called()
        signals.assert_not_called()

    def test_preview_and_failed_manual_send_preserve_watcher_heartbeat(self):
        for action, expected in (("preview", 0), ("send", 2)):
            with self.subTest(action=action):
                self.args.action = action
                self.assertEqual(self.run_job(), expected)
                self.assertEqual(self.status.read_text(), '{"state":"running"}')
        self.build.assert_called_once_with(self.paths.notices("ipo-watch"), "unused")
        self.perform.assert_called_once()

    def test_recovery_cli_preserves_failure_exit_and_redacts_sdk_errors(self):
        with TemporaryDirectory() as tmp, patch.object(cross_spot, "DIRECTORY", Path(tmp)), \
             patch.object(cross_spot, "dispatch") as dispatch, redirect_stderr(StringIO()) as err:
            dispatch.return_value = dict(id="test", state="attention")
            self.assertEqual(cross_spot.recover_command(SimpleNamespace()), 1)
            dispatch.side_effect = RuntimeError("signed_url?secret=do-not-print")
            self.assertEqual(cross_spot.recover_command(SimpleNamespace()), 1)
            self.assertNotIn("do-not-print", err.getvalue())
        with patch("sys.argv", ["quant-trader", "cross-spot", "recover", "a" * 24]), \
             patch.object(cross_spot, "recover_command") as run, redirect_stderr(StringIO()), \
             self.assertRaises(SystemExit) as result:
            main()
        self.assertEqual(result.exception.code, 2)
        run.assert_not_called()
