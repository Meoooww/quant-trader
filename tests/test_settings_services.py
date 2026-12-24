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

    def test_stop_all_unloads_only_registered_agents(self):
        home = self.root
        agents = home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        for suffix, *_ in services.SERVICES.values():
            (agents / f"local.quant-trader.{suffix}.plist").write_text("plist")
        success = SimpleNamespace(returncode=0, stderr="")
        with patch.object(services.Path, "home", return_value=home), \
             patch.object(services, "PATHS", RuntimePaths(home / "var")), \
             patch.object(services, "_service_processes", return_value=[]), \
             patch.object(services, "launch", return_value=success) as launch:
            self.assertEqual(services.stop_all(), 0)
        self.assertEqual(launch.call_count, len(services.SERVICES))
        self.assertTrue(all(call.args[0] == "bootout" for call in launch.call_args_list))
        self.assertEqual(list(agents.iterdir()), [])

    def test_stop_all_reports_launchd_reentrancy_failure(self):
        home = self.root
        agents = home / "Library/LaunchAgents"
        agents.mkdir(parents=True)
        installed = agents / "local.quant-trader.mac-notes.plist"
        installed.write_text("plist")
        failure = SimpleNamespace(returncode=141, stderr="141: Reentrancy avoided")
        with patch.object(services.Path, "home", return_value=home), \
             patch.object(services, "PATHS", RuntimePaths(home / "var")), \
             patch.object(services, "_service_processes", return_value=[]), \
             patch.object(services, "launch", return_value=failure):
            self.assertEqual(services.stop_all(), 1)
        self.assertTrue(installed.exists())

    def test_service_process_scan_matches_registered_worker_arguments(self):
        output = ("123 /usr/bin/python -m quant_trader ipo-watch watch --config configs/local/ipo.toml\n"
                  "456 /usr/bin/python -m unrelated ipo-watch watch\n"
                  "457 /bin/sh -c /usr/bin/python -m quant_trader ipo-watch watch\n"
                  "458 /usr/bin/caffeinate -i /usr/bin/python -m quant_trader.execution.cross_watch\n"
                  f"789 /usr/bin/python {services.ROOT / 'scripts/serve_daily_dashboard.py'}\n")
        result = SimpleNamespace(returncode=0, stdout=output, stderr="")
        with patch.object(services.subprocess, "run", return_value=result):
            self.assertEqual(services._service_processes(), [(123, "ipo"), (458, "cross"), (789, "daily-dashboard")])
