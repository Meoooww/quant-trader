import plistlib
from support import Case
from types import SimpleNamespace
from unittest.mock import patch

from quant_trader.monitoring import services
from quant_trader.runtime_paths import RuntimePaths
from quant_trader.settings import section


class SharedSettingsServiceTest(Case):
    def test_config_files_isolate_credentials_and_reload(self):
        from quant_trader.notifications.config import load_settings
        from quant_trader.notifications.digest_config import load_digest
        setting, api, daily = (self.root / name for name in ("setting.toml", "api.toml", "daily-digest.toml"))
        setting.write_text('[notifications]\nenabled=true\n')
        daily.write_text('enabled=false\nsend_time="08:00"\ntimezone="Asia/Shanghai"\n')
        for token in ("first", "updated"):
            api.write_text(f'[pushover]\ntoken="{token}"\nuser="user"\ndevice="phone"\n')
            self.assertEqual(load_settings(daily)["token"], token)
            self.assertFalse(load_digest(daily).enabled)
            self.assertEqual(section("pushover", setting), {})
        with self.assertRaises(ValueError):
            section("pushover", setting, required=True)
        api.write_text('pushover="wrong"')
        with self.assertRaises(ValueError):
            load_settings(setting)

    def test_restart_preserves_deadline_and_contract(self):
        home = self.root
        folder = home / "Library/LaunchAgents"
        folder.mkdir(parents=True)
        installed = folder / "local.quant-trader.okx-demo-watch.plist"
        original = dict(ProgramArguments=["python", "-m", "quant_trader.execution.basis_watch",
                                          "--until", "12345", "--contract", "original"])
        installed.write_bytes(plistlib.dumps(original))
        success = SimpleNamespace(returncode=0, stdout="state = running", stderr="")
        with patch.object(services.Path, "home", return_value=home), \
             patch.object(services, "PATHS", RuntimePaths(home / "var")), \
             patch.object(services, "launch", return_value=success) as launch:
            services.manage("basis", "restart", SimpleNamespace())
        self.assertEqual(plistlib.loads(installed.read_bytes()), original)
        self.assertEqual([c.args[0] for c in launch.call_args_list], ["print", "bootout", "bootstrap"])

    def test_ipo2_restart_rebuilds_config_path(self):
        home = self.root
        folder = home / "Library/LaunchAgents"
        folder.mkdir(parents=True)
        installed = folder / "local.quant-trader.ipo-watch2.plist"
        installed.write_bytes(plistlib.dumps(dict(ProgramArguments=["python", "--config", "old-setting.toml"])))
        success = SimpleNamespace(returncode=0, stdout="state = running", stderr="")
        args = SimpleNamespace(config=self.root / "ipo.toml")
        with patch.object(services.Path, "home", return_value=home), \
             patch.object(services, "PATHS", RuntimePaths(home / "var")), \
             patch.object(services, "launch", return_value=success):
            services.manage("ipo2", "restart", args)
        spec = plistlib.loads(installed.read_bytes())
        self.assertEqual(spec["ProgramArguments"][-2:], ["--config", str(args.config.resolve())])

    def test_inaccessible_launchd_does_not_stop_or_replace_service(self):
        failure = SimpleNamespace(returncode=141, stderr="inaccessible")
        with patch.object(services, "launch", return_value=failure) as launch:
            with self.assertRaisesRegex(RuntimeError, "inaccessible"):
                services.manage("basis", "restart", SimpleNamespace())
        self.assertEqual(launch.call_count, 1)
