import importlib.util
from pathlib import Path
import plistlib
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location("restore_dashboards", Path(__file__).parents[1]/"scripts/restore_dashboard_agents.py")
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)


class RestoreTest(unittest.TestCase):
    def test_inaccessible_domain_does_not_stop_anything(self):
        with patch("sys.argv", ["restore", "--apply"]), patch.object(restore.subprocess, "run", return_value=SimpleNamespace(returncode=141, stderr="blocked")), patch.object(restore, "stop_process") as stop:
            with self.assertRaisesRegex(RuntimeError, "未停止任何进程"):
                restore.main()
            stop.assert_not_called()

    def test_pid_reuse_is_not_terminated(self):
        with patch.object(restore, "command", return_value="another app"), patch.object(restore.os, "kill") as kill:
            with self.assertRaisesRegex(RuntimeError, "身份已变化"):
                restore.stop_process(42, "basis_watch")
            kill.assert_not_called()

    def test_failed_activation_restores_original_process(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home/"Library/LaunchAgents"
            folder.mkdir(parents=True)
            original = dict(ProgramArguments=["python", "-m", "example"],
                            EnvironmentVariables={"TASK_TEST": "1"},
                            StandardOutPath=str(home/"out.log"), StandardErrorPath=str(home/"err.log"))
            (folder/"test.plist").write_bytes(plistlib.dumps(original))
            status = SimpleNamespace(returncode=0, stdout="state = not running", stderr="")
            failure = SimpleNamespace(returncode=1, stdout="", stderr="failed")
            with patch.object(restore.Path, "home", return_value=home), patch.object(restore.subprocess, "run", side_effect=[status, failure]), patch.object(restore, "stop_process") as stop, patch.object(restore.subprocess, "Popen") as spawn:
                with self.assertRaisesRegex(RuntimeError, "已按原配置恢复"):
                    restore.activate("gui/501", "test", 42, "example")
                stop.assert_called_once_with(42, "example")
                self.assertEqual(spawn.call_args.args[0], original["ProgramArguments"])
                self.assertTrue(spawn.call_args.kwargs["start_new_session"])
                self.assertEqual(spawn.call_args.kwargs["env"]["TASK_TEST"], "1")


if __name__ == "__main__":
    unittest.main()
