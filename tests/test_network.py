from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from support import Case
from quant_trader import network
from quant_trader.network import http_session, load_proxy


PROXY = "http://127.0.0.1:7890"
PROXIES = {"http": PROXY, "https": PROXY}
ENV = {"HTTP_PROXY": "http://wrong.invalid:1", "HTTPS_PROXY": "http://wrong.invalid:1",
       "ALL_PROXY": "http://wrong.invalid:1", "NO_PROXY": "*"}


class NetworkTest(Case):
    def test_auto_proxy_recognizes_ikuuu_process_spelling(self):
        output = SimpleNamespace(stdout="p123\nciKuuuVPNCore\nn127.0.0.1:7890\n", returncode=0)
        with patch.object(network.subprocess, "run", return_value=output) as run:
            self.assertEqual(list(network._local_proxies()), [PROXY])
        self.assertIn("iKuuu", run.call_args.args[0])

    def test_shared_config_includes_ipo_and_push_and_allows_exceptions(self):
        from quant_trader.notifications.config import load_settings
        from quant_trader.strategies.ipo_config import load_ipo
        config = self.root / "api.toml"
        setting = self.root / "setting.toml"
        ipo = self.root / "ipo.toml"
        setting.write_text((Path(__file__).resolve().parents[1] / "configs/examples/setting.toml").read_text()
                           .replace("enabled = false", "enabled = true"))
        ipo.write_text((Path(__file__).resolve().parents[1] / "configs/examples/ipo.toml").read_text()
                        .replace("enabled = false", "enabled = true"))
        config.write_text('[network]\nproxy="auto"\n[binance.demo]\nproxy=""\n'
                          f'[daily_digest]\nproxy="{PROXY}"\n[pushover]\ntoken="t"\nuser="u"\ndevice="d"\n')
        self.assertEqual(load_settings(setting)["proxy"], "auto")
        self.assertEqual(load_ipo(ipo).proxy, "auto")
        self.assertEqual(load_proxy("okx.demo.network", config), "auto")
        self.assertEqual(load_proxy("binance.demo", config), "")
        self.assertEqual(load_proxy("daily_digest", config), PROXY)

    def test_auto_switches_on_next_request_without_replaying_sdk_order_or_going_direct(self):
        from binance_common.errors import NetworkError
        from quant_trader.gateways.binance import account
        config = self.root / "api.toml"
        config.write_text('[network]\nproxy="auto"\n[binance.demo]\napi_key="test"\napi_secret="test"')
        fallback = "http://127.0.0.1:1082"
        self.enterContext(patch.object(account, "CONFIG", config))
        self.enterContext(patch.dict("os.environ", ENV, clear=True))
        self.enterContext(patch.object(network, "_auto", network._AutoProxy()))
        self.enterContext(patch.object(network, "_system_proxies", return_value=[PROXY]))
        local = self.enterContext(patch.object(network, "_local_proxies", return_value=[fallback]))
        self.enterContext(patch.object(network, "_usable", side_effect=[True, False, True, False, False]))
        send = self.enterContext(patch.object(requests.adapters.HTTPAdapter, "send",
                                              side_effect=requests.exceptions.ProxyError("offline")))
        api = account.client("demo")
        self.addCleanup(api._session.close)
        with self.assertRaises(NetworkError):
            api.new_order(symbol="BTCUSDT", side="BUY", type="LIMIT", quantity=0.01,
                          price=1, time_in_force="FOK", new_client_order_id="offline-test")
        send.assert_called_once()
        local.assert_not_called()
        self.assertEqual(send.call_args.kwargs["proxies"], PROXIES)
        with self.assertRaises(NetworkError):
            api.ping()
        self.assertEqual(send.call_args.kwargs["proxies"]["https"], fallback)
        with self.assertRaises(NetworkError):
            api.ping()
        self.assertEqual(send.call_count, 2)  # No route: stopped before reaching the transport.

    def test_config_overrides_environment_and_explicit_direct(self):
        config = self.root / "api.toml"
        with patch.dict("os.environ", ENV, clear=True):
            for value, expected in [(f'"{PROXY}"', PROXIES), ('""', {})]:
                config.write_text(f"[provider]\nproxy={value}\n")
                with http_session(load_proxy("provider", config)) as session:
                    route = session.merge_environment_settings("https://example.com", {}, False, True, None)
                    self.assertEqual(route["proxies"], expected)
            for value in ('true', '"localhost:7890"', '"http://localhost:bad"'):
                config.write_text(f"[provider]\nproxy={value}\n")
                with self.assertRaises(ValueError):
                    load_proxy("provider", config)

    def test_binance_sdk_routes_all_clients_and_does_not_retry_orders(self):
        from binance_common.errors import NetworkError
        from quant_trader.gateways.binance import account
        config = self.root / "api.toml"
        config.write_text("\n".join(f'[binance.{name}]\nproxy="{PROXY}"\napi_key="test"\napi_secret="test"'
                                   for name in ("demo", "live", "public")))
        with patch.object(account, "CONFIG", config), patch.dict("os.environ", ENV, clear=True):
            clients = [account.client("demo"), account.client("live"),
                       account.rest_client("https://data-api.binance.vision", "binance.public", timeout=5000)]
            for api in clients:
                self.addCleanup(api._session.close)
                with patch.object(requests.Session, "send", side_effect=requests.ConnectionError("offline")) as send:
                    with self.assertRaises(NetworkError):
                        api.ping()
                    self.assertEqual(send.call_args.kwargs["proxies"], PROXIES)
                    send.assert_called_once()
            with patch.object(requests.Session, "send", side_effect=requests.ConnectionError("offline")) as send:
                with self.assertRaises(NetworkError):
                    clients[0].new_order(symbol="BTCUSDT", side="BUY", type="LIMIT", quantity=0.01,
                                         price=1, time_in_force="FOK", new_client_order_id="offline-test")
                send.assert_called_once()
                self.assertEqual(send.call_args.args[0].method, "POST")
                self.assertEqual(send.call_args.kwargs["proxies"], PROXIES)

    def test_okx_uses_config_without_environment_and_keeps_post_single_attempt(self):
        from quant_trader.gateways.okx import basis_demo
        config = self.root / "api.toml"
        config.write_text(f'[okx.demo]\nkey="test"\nsecret="test"\npassphrase="test"\n'
                          f'[okx.demo.network]\nproxy="{PROXY}"\naccount_config_retries=3\n')
        with patch.object(basis_demo, "API_CONFIG", config), patch.dict("os.environ", ENV, clear=True):
            gateway = basis_demo.DemoGateway(None)
            with patch.object(requests.Session, "send", side_effect=requests.ConnectionError("offline")) as send:
                with self.assertRaises(requests.ConnectionError):
                    gateway.api("trade/order", body={"clOrdId": "offline-test"})
                send.assert_called_once()
                self.assertEqual(send.call_args.args[0].method, "POST")
                self.assertEqual(send.call_args.kwargs["proxies"], PROXIES)

    def test_ipo_calendar_receives_same_explicit_proxy_as_valuation_and_cibo(self):
        from quant_trader.notifications import ipo_watch
        from quant_trader.strategies.ipo_config import load_ipo
        settings = replace(load_ipo(Path(__file__).resolve().parents[1] / 'configs/examples/ipo.toml'),
                           markets=("HK", "CN"), proxy=PROXY)
        args = SimpleNamespace(action="preview", as_of=None, replay=None, output=None)
        def inspect(settings, client, market, now, calendar, replay):
            for session in (client.session, market.quotes.session, calendar.session):
                route = session.merge_environment_settings("https://example.com", {}, False, True, None)
                self.assertEqual(route["proxies"], PROXIES)
            return {"body": "offline", "errors": []}, {}
        with patch.dict("os.environ", ENV, clear=True), patch.object(ipo_watch, "collect", side_effect=inspect), \
                patch.object(ipo_watch, "Reports") as reports, patch("builtins.print"):
            reports.return_value.save.side_effect = lambda report, *args: report
            self.assertEqual(ipo_watch.perform(settings, None, args), 0)
