from support import Case, notice_service
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo


from quant_trader.data.digest_quotes import PublicQuotes, Quote
from quant_trader.notifications.daily_digest import _http_session, perform, queue_daily, run
from quant_trader.notifications.digest_config import DigestSettings, Item, load_digest
from quant_trader.notifications.service import NotificationService, WorkerAlreadyRunning
from quant_trader.notifications.store import Store


NOW = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
STOCK = Item("stocks", "NVDA", False, "NVDA", "yahoo", "USD")
BASE = DigestSettings(True, time(8), ZoneInfo("Asia/Shanghai"), (STOCK,))


class ConfigAndFormatTest(Case):
    def setUp(self):
        super().setUp()
        self.path = self.root / "daily-digest.toml"

    def config(self, text):
        self.path.write_text(text)
        return load_digest(self.path)

    def test_bad_fields_fail_instead_of_silently_ignoring_list(self):
        header = 'send_time = "08:00"\ntimezone = "Asia/Shanghai"\n'
        for text in ['stock = []', 'enabled = "true"', 'crypto = {}',
                     '[[ipo]]\nname = "X"\nevent = "Hi"\nfocus = "true"',
                     '[[ipo]]\nname = "X"\nevent = "Hi"\nunexpected = true',
                     '[[stocks]]\nname = "X"\nsymbol = "X"\nprovider = "auto"\ncurrency = "USD"',
                     '[[crypto]]\nname = "B"\nsymbol = "BTC-USDT"\nprovider = "okx"\ncurrency = "USD"']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.config(header + text)
        for value in ('-1', '19', 'true', '"2"'):
            with self.assertRaises(ValueError):
                self.config(header + 'gold=[{name="gold",provider="metalsdev",decimal_places=' + value + '}]')
        for clock in ("25:00", "8:00", "08:00:01"):
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                self.config(f'send_time = "{clock}"\ntimezone = "Asia/Shanghai"')

    def test_ipo_calendar_is_loaded_from_sibling_ipo_config(self):
        from quant_trader.settings import IPO_CONFIG
        ipo = self.root / IPO_CONFIG.name
        self.path.write_text('send_time="08:00"\ntimezone="Asia/Shanghai"\n')
        ipo.write_text('[ipo_calendar]\nmarkets=["HK"]\ndays_back=2\ndays_ahead=5\nfocus=["HK:00977"]\n')
        settings = load_digest(self.path)
        self.assertEqual(settings.ipo_calendar.markets, ("HK",))
        self.assertEqual(settings.ipo_calendar.days_back, 2)
        self.assertEqual(settings.ipo_calendar.focus, ("HK:00977",))
        with self.assertRaises(ValueError):
            self.config('send_time="08:00"\ntimezone="Asia/Shanghai"\n[ipo_calendar]\nmarkets=[]\n')


class DailyProxyTest(Case):
    def test_preview_reads_selected_api_for_both_sources_on_every_run(self):
        config = self.root / "api.toml"
        args = SimpleNamespace(action="preview", offline=False, config=self.root / "daily-digest.toml")
        env_proxy = "http://environment.invalid:7890"
        for setting, expected in [("", env_proxy), ('proxy = ""', None),
                                  ('proxy = "http://127.0.0.1:7890"', "http://127.0.0.1:7890")]:
            config.write_text("[daily_digest]\n" + setting)
            def inspect(settings, reader, now, ipo_reader):
                for session in (reader.session, ipo_reader.session):
                    route = session.merge_environment_settings("https://example.com", {}, False, True, None)
                    self.assertEqual(route["proxies"].get("https"), expected)
                return "preview"
            with self.subTest(setting=setting), patch.dict("os.environ", {"HTTPS_PROXY": env_proxy}, clear=True), \
                    patch("quant_trader.notifications.daily_digest.render_message", side_effect=inspect) as render, \
                    patch("builtins.print"):
                self.assertEqual(perform(BASE, None, args), 0)
                render.assert_called_once()

    def test_invalid_proxy_fails_before_fetching(self):
        config = self.root / "api.toml"
        for setting in ('proxy = true', 'proxy = "localhost:7890"', 'porxy = "http://localhost:7890"'):
            config.write_text("[daily_digest]\n" + setting)
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                _http_session(config)


class PublicQuotesTest(unittest.TestCase):
    def setUp(self):
        self.transport = Mock()
        self.reader = PublicQuotes(self.transport)
        self.addCleanup(self.reader.close)

    def yahoo(self, **kwargs):
        meta = dict(symbol="NVDA", regularMarketPrice=123.4, regularMarketTime=NOW.timestamp() - 300,
                    currency="USD", currentTradingPeriod={"regular": {
                        "start": NOW.timestamp() - 3600, "end": NOW.timestamp() + 3600}})
        meta.update(kwargs)
        self.transport.get.return_value.json.return_value = {"chart": {"result": [{"meta": meta}], "error": None}}
        return self.reader.read(STOCK, NOW)

    def test_no_unverified_previous_close_or_invalid_prices(self):
        for changes in (dict(regularMarketTime=None), dict(regularMarketPrice=None, previousClose=42),
                        dict(regularMarketPrice="NaN"), dict(regularMarketPrice=-1),
                        dict(regularMarketPrice="Infinity"), dict(symbol="OTHER"), dict(currency="HKD"),
                        dict(regularMarketTime=NOW.timestamp() + 120)):
            with self.subTest(changes=changes):
                self.assertIsNone(self.yahoo(**changes))

    def test_metals_units_freshness_partial_failure_and_per_message_cache(self):
        gold = Item("gold", "黄金", symbol="gold", provider="metalsdev", currency="CNY/g")
        fx = Item("usd", "美元汇率", symbol="USD/CNY", provider="metalsdev", currency="CNY")
        fresh, old = NOW.isoformat(), (NOW - timedelta(seconds=301)).isoformat()
        cases = [({}, True, True), ({"metals":{}}, False, True),
                 ({"timestamps":{"metal":old,"currency":fresh}}, False, True),
                 ({"timestamps":{"currency":fresh}}, False, True),
                 ({"timestamps":{"metal":fresh,"currency":old}}, False, False),
                 ({"currencies":{"CNY":"0"}}, False, False),
                 ({"timestamps":{},"timestamp":fresh}, True, True),
                 ({"unit":"g"}, False, False)]
        for changes, gold_ok, fx_ok in cases:
            with self.subTest(changes=changes), patch.dict("os.environ", {"METALS_DEV_API_KEY":"test-key"}):
                reader = PublicQuotes(self.transport)
                self.addCleanup(reader.close)
                self.transport.reset_mock()
                payload = dict(status="success", currency="USD", unit="toz", metals={"gold":"2000"},
                               currencies={"CNY":"0.125"}, timestamps={"metal":fresh,"currency":fresh})
                self.transport.get.return_value.json.return_value = {**payload, **changes}
                g, rate = reader.read(gold, NOW), reader.read(fx, NOW)
                self.assertEqual((g is not None, rate is not None), (gold_ok, fx_ok))
                if g:
                    self.assertEqual(g.price, Decimal(2000) * Decimal(8) / Decimal("31.1034768"))
                if rate:
                    self.assertEqual(rate.price, Decimal(8))
                self.assertEqual(self.transport.get.call_count, 1)
                self.assertEqual(self.transport.get.call_args.kwargs["params"]["api_key"], "test-key")
                reader.read(gold, NOW + timedelta(days=1))
                self.assertEqual(self.transport.get.call_count, 2)


class DailyDeliveryTest(Case):
    def setUp(self):
        super().setUp()
        self.path = self.root / "notices.sqlite3"
        self.service = notice_service(self.path, ("pushover",))
        self.channel = self.service.channels["pushover"]
        self.reader = Mock(read=Mock(return_value=None))

    def test_generation_crossing_midnight_is_discarded(self):
        start = NOW.replace(hour=15, minute=59, second=59)
        end = start + timedelta(seconds=3)
        with patch("quant_trader.notifications.daily_digest.datetime") as clock:
            clock.now.side_effect = [start, end]
            clock.combine = datetime.combine
            clock.min = datetime.min
            self.assertEqual(queue_daily(BASE, self.service, self.reader), "date_changed")
        self.assertEqual(self.service.store.rows(), [])

    def manual_run(self, service=None, price="123.99", extra_items=()):
        args = SimpleNamespace(action="send", config="unused", offline=False,
                               notification_config=None, wait=3)
        sender = service or NotificationService(Store(self.path), {"pushover": self.channel})
        with patch("quant_trader.notifications.daily_digest.load_settings",
                   return_value=replace(BASE, enabled=False, items=(STOCK, *extra_items))), \
             patch("quant_trader.notifications.jobs.build_service", return_value=sender), \
             patch.object(PublicQuotes, "read", return_value=Quote(Decimal(price), "USD", NOW, "Yahoo")) as read, \
             patch("builtins.print"):
            result = run(args)
        read.assert_called_once()
        return result

    def test_manual_send_repeats_when_disabled_and_fetches_each_time(self):
        self.assertEqual(self.manual_run(price="123.99"), 0)
        self.assertEqual(self.manual_run(price="456.78"), 0)
        self.assertEqual(self.channel.send.call_count, 2)
        notices = [call.args[0] for call in self.channel.send.call_args_list]
        self.assertEqual(notices[0].body, "NVDA：123")
        self.assertEqual(notices[1].body, "NVDA：456")
        self.assertNotEqual(notices[0].event_id, notices[1].event_id)
        self.assertEqual(len(self.service.store.rows()), 2)
        for notice in notices:
            self.assertEqual(notice.expires_at - notice.created_at, 3600)
        # Manual messages do not consume the scheduled daily identity.
        self.assertEqual(queue_daily(BASE, self.service, self.reader, NOW), "queued")
        self.assertEqual(queue_daily(BASE, self.service, self.reader, NOW), "already_queued")

    def test_manual_send_takes_over_if_other_sender_exits(self):
        candidate = NotificationService(Store(self.path), {"pushover": self.channel})
        start = candidate.start
        attempts = []
        def competing_start():
            attempts.append(True)
            if len(attempts) == 1:
                raise WorkerAlreadyRunning("other sender")
            return start()
        with patch.object(candidate, "start", side_effect=competing_start):
            self.assertEqual(self.manual_run(service=candidate), 0)
        self.assertEqual(len(attempts), 2)
        self.channel.send.assert_called_once()
