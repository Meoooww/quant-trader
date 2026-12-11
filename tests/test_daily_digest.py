from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import requests

from quant_trader.data.digest_quotes import PublicQuotes, Quote
from quant_trader.notifications.daily_digest import (
    OfflineQuotes, latest, make_notice, queue_daily, render_message, render_section, run,
)
from quant_trader.notifications.digest_config import DigestSettings, Item, load_digest
from quant_trader.notifications.config import Settings
from quant_trader.notifications.digest_delivery import split_notice
from quant_trader.notifications.models import DeliveryError
from quant_trader.notifications.service import NotificationService, WorkerAlreadyRunning
from quant_trader.notifications.store import Store


NOW = datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)
STOCK = Item("stocks", "NVDA", False, "NVDA", "yahoo", "USD")
BASE = DigestSettings(True, time(8), ZoneInfo("Asia/Shanghai"), (STOCK,))


class ConfigAndFormatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "digest.toml"

    def config(self, text):
        self.path.write_text(text)
        return load_digest(self.path)

    def test_config_order_is_fixed_across_categories_and_manual_within_each(self):
        config = self.config('''enabled = true
send_time = "08:30"
timezone = "Asia/Shanghai"
[[stocks]]
name = "Second"
symbol = "NVDA"
provider = "yahoo"
currency = "USD"
[[stocks]]
name = "First"
symbol = "PDD"
provider = "yahoo"
currency = "USD"
focus = true
[[ipo]]
name = "Company"
event = "截止日期待确认"
[[crypto]]
name = "BTC"
symbol = "BTC-USDT"
provider = "okx"
currency = "USDT"
''')
        self.assertEqual([i.name for i in config.items], ["Company", "BTC", "Second", "First"])
        self.assertEqual(config.send_time, time(8, 30))
        body = render_message(config, OfflineQuotes(), NOW)
        self.assertEqual(body.splitlines(), ["BTC：None", "Second：None", "* First：None",
                                            "IPO：Company（截止日期待确认）"])

    def test_bad_fields_fail_instead_of_silently_ignoring_list(self):
        header = 'send_time = "08:00"\ntimezone = "Asia/Shanghai"\n'
        for text in ['stock = []', 'enabled = "true"', 'crypto = {}',
                     '[[ipo]]\nname = "X"\nevent = "Hi"\nfocus = "true"',
                     '[[ipo]]\nname = "X"\nevent = "Hi"\nunexpected = true',
                     '[[stocks]]\nname = "X"\nsymbol = "X"\nprovider = "auto"\ncurrency = "USD"',
                     '[[crypto]]\nname = "B"\nsymbol = "BTC-USDT"\nprovider = "okx"\ncurrency = "USD"']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.config(header + text)
        for clock in ("25:00", "8:00", "08:00:01"):
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                self.config(f'send_time = "{clock}"\ntimezone = "Asia/Shanghai"')

    def test_quotes_show_integer_part_and_focus_without_metadata(self):
        items = (replace(STOCK, category="indices", name="纳指", currency=""), replace(STOCK, focus=True))
        quote = Quote(Decimal("12345.99"), "USD", NOW - timedelta(days=1), "Yahoo", True)
        body = render_message(replace(BASE, items=items), Mock(read=Mock(return_value=quote)), NOW)
        self.assertEqual(body, "纳指：12345\n* NVDA：12345")
        self.assertEqual(quote.price, Decimal("12345.99"))
        self.assertEqual(quote.at, NOW - timedelta(days=1))

    def test_decimal_places_is_bounded_integer_and_defaults_to_zero(self):
        header = 'send_time = "08:00"\ntimezone = "Asia/Shanghai"\n'
        for category, provider in (('crypto', 'yahoo'), ('gold', 'metalsdev'), ('indices', 'yahoo'),
                                   ('stocks', 'yahoo'), ('usd', 'metalsdev'), ('treasury', 'treasury')):
            row = f'[[{category}]]\nname = "X"\nprovider = "{provider}"\n'
            if category in ('crypto', 'indices', 'stocks'):
                row += 'symbol = "X"\ncurrency = "USD"\n'
            self.assertEqual(self.config(header + row).items[0].decimal_places, 0)
            for places in (0, 1, 4, 18):
                config = self.config(header + row + f'decimal_places = {places}\n')
                self.assertEqual(config.items[0].decimal_places, places)
            for value in ('true', 'false', '"2"', '1.5', '-1', '19', '[]'):
                with self.subTest(category=category, value=value), self.assertRaisesRegex(ValueError, 'decimal_places'):
                    self.config(header + row + f'decimal_places = {value}\n')
        with self.assertRaisesRegex(ValueError, 'decimal_places'):
            self.config(header + 'decimal_places = 2\n')

    def test_decimal_switch_preserves_values_and_compact_layout_in_all_categories(self):
        items = tuple(Item(category, category, symbol=category, focus=True)
                      for category in ('crypto', 'gold', 'indices', 'stocks', 'usd', 'treasury'))
        items += (Item('stocks', 'missing', symbol='missing'), Item('ipo', 'Company', event='申购'))
        for raw, places, expected_value in (
            ('123.99', 0, '123'), ('123.99', 1, '123.9'), ('123.9', 2, '123.90'),
            ('0.000001', 6, '0.000001'), ('0.000001', 4, '0.0000'),
            ('-1.29', 1, '-1.2'), ('-0.05', 0, '0'), ('-0.05', 1, '0.0'),
            ('1E+3', 2, '1000.00'), ('1.2', 18, '1.200000000000000000'),
        ):
            quote = Quote(Decimal(raw), 'USD', NOW, 'test', True)
            reader = Mock(read=lambda item, now: None if item.name == 'missing' else quote)
            with self.subTest(raw=raw, places=places):
                configured = tuple(replace(item, decimal_places=places) for item in items)
                body = render_message(replace(BASE, items=configured), reader, NOW)
                expected = [f'* {item.name}：{expected_value}' for item in items[:-2]]
                self.assertEqual(body.splitlines(), expected + ['missing：None', 'IPO：Company（申购）'])
                self.assertEqual(quote.price, Decimal(raw))

    def test_decimal_settings_are_independent_even_for_the_same_quote(self):
        config = self.config('''send_time = "08:00"
timezone = "Asia/Shanghai"
[[usd]]
name = "美元汇率"
provider = "metalsdev"
decimal_places = 2
[[usd]]
name = "美元整数"
provider = "metalsdev"
decimal_places = 0
[[treasury]]
name = "国债"
provider = "treasury"
decimal_places = 0
''')
        reader = Mock(read=Mock(side_effect=[Quote(Decimal('6.73'), 'CNY', NOW, 'test'),
                                             Quote(Decimal('4.78'), '%', NOW, 'test')]))
        self.assertEqual(render_message(config, reader, NOW), '美元汇率：6.73\n美元整数：6\n国债：4')
        self.assertEqual(reader.read.call_count, 2)

    def test_duplicate_ticker_is_fetched_once_but_not_removed_from_user_list(self):
        reader = Mock(read=Mock(return_value=None))
        body = render_message(replace(BASE, items=(STOCK, replace(STOCK, name="Second"))), reader, NOW)
        self.assertIn("NVDA：None\nSecond：None", body)
        reader.read.assert_called_once()

    def test_new_market_rows_truncate_without_units_or_timestamps(self):
        items = (
            Item("gold", "黄金", symbol="gold", provider="metalsdev", currency="CNY/g"),
            Item("stocks", "长江电力", symbol="600900.SS", provider="yahoo", currency="CNY"),
            Item("usd", "美元汇率", symbol="USD/CNY", provider="metalsdev", currency="CNY"),
            Item("treasury", "美国 2 年期国债", symbol="2 Yr", provider="treasury", currency="%"),
        )
        reader = Mock(read=Mock(side_effect=lambda item, now: {
            "gold": Quote(Decimal("500.125"), "CNY/g", NOW, "Metals.Dev"),
            "stocks": Quote(Decimal("30.5"), "CNY", NOW, "Yahoo"),
            "usd": Quote(Decimal("7.12345"), "CNY", NOW, "Metals.Dev"),
            "treasury": Quote(Decimal("3.55"), "%", NOW, "U.S. Treasury", True),
        }[item.category]))
        body = render_message(replace(BASE, items=items), reader, NOW)
        self.assertEqual(body.splitlines(), [
            "黄金：500",
            "长江电力：30",
            "美元汇率：7",
            "美国 2 年期国债：3",
        ])

    def test_empty_lists_and_oversized_messages(self):
        self.assertEqual(render_message(replace(BASE, items=()), OfflineQuotes(), NOW), "")
        oversized = Item("ipo", "Company", event="X" * 1024)
        body = render_message(replace(BASE, items=(oversized,)), OfflineQuotes(), NOW)
        parts = split_notice(make_notice(BASE, body, NOW))
        self.assertEqual("".join(n.body for n in parts), body)
        self.assertTrue(all(len(n.body) <= 1024 for n in parts))

    def test_committed_template_loads_disabled(self):
        config = load_digest(Path(__file__).resolve().parents[1] / "configs/examples/daily-digest.toml")
        self.assertFalse(config.enabled)
        self.assertEqual([i.category for i in config.items], ["crypto", "gold", "indices", "stocks",
                                                               "stocks", "stocks", "stocks", "stocks",
                                                               "usd", "treasury"])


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

    def test_yahoo_regular_quote(self):
        result = self.yahoo()
        self.assertEqual(result.price, Decimal("123.4"))
        self.assertEqual(result.at, NOW - timedelta(seconds=300))
        self.assertFalse(result.close)
        self.assertEqual(self.transport.get.call_args.kwargs["timeout"], 5)

    def test_yahoo_close_preserves_real_time_not_fetch_time(self):
        session = {"regular": {"start": NOW.timestamp() - 3600, "end": NOW.timestamp() - 600}}
        result = self.yahoo(regularMarketTime=NOW.timestamp() - 600, currentTradingPeriod=session)
        self.assertTrue(result.close)
        self.assertEqual(result.at, NOW - timedelta(seconds=600))
        self.assertTrue(self.yahoo(regularMarketTime=NOW.timestamp() - 86400).close)

    def test_no_unverified_previous_close_or_invalid_prices(self):
        for changes in (dict(regularMarketTime=None), dict(regularMarketPrice=None, previousClose=42),
                        dict(regularMarketPrice="NaN"), dict(regularMarketPrice=-1),
                        dict(regularMarketPrice="Infinity"), dict(symbol="OTHER"), dict(currency="HKD"),
                        dict(regularMarketTime=NOW.timestamp() + 120)):
            with self.subTest(changes=changes):
                self.assertIsNone(self.yahoo(**changes))

    def test_okx_quote_and_bad_responses(self):
        item = Item("crypto", "BTC", False, "BTC-USDT", "okx", "USDT")
        row = {"instId": "BTC-USDT", "last": "90000.1", "ts": str(int(NOW.timestamp() * 1000))}
        response = self.transport.get.return_value
        response.json.return_value = {"code": "0", "data": [row]}
        result = self.reader.read(item, NOW)
        self.assertEqual((result.currency, result.at), ("USDT", NOW))
        for payload in ({"code": "0", "data": []}, {"code": "51000", "data": [row]},
                        {"code": "0", "data": [dict(row, instId="ETH-USDT")]}, {}):
            with self.subTest(payload=payload):
                response.json.return_value = payload
                self.assertIsNone(self.reader.read(item, NOW))

    def test_provider_failures_are_missing_data(self):
        for exc in (requests.Timeout(), requests.HTTPError(), ValueError("bad JSON")):
            with self.subTest(exc=exc):
                self.transport.get.side_effect = exc
                self.assertIsNone(self.reader.read(STOCK, NOW))

    def test_metals_latest_shares_one_fresh_response_for_gold_and_fx(self):
        payload = {"status": "success", "currency": "USD", "unit": "toz",
                   "timestamps": {"metal": NOW.isoformat(), "currency": (NOW - timedelta(seconds=90)).isoformat()},
                   "metals": {"gold": "2000"}, "currencies": {"CNY": "0.125"}}
        self.transport.get.return_value.json.return_value = payload
        gold = Item("gold", "黄金", False, "gold", "metalsdev", "CNY/g")
        fx = Item("usd", "美元汇率", False, "USD/CNY", "metalsdev", "CNY")
        with patch.dict("os.environ", {"METALS_DEV_API_KEY": "test-key"}):
            g = self.reader.read(gold, NOW)
            rate = self.reader.read(fx, NOW)
        self.assertEqual(rate.price, Decimal("8"))
        self.assertEqual(g.price, Decimal(2000) * Decimal(8) / Decimal("31.1034768"))
        self.assertEqual(self.transport.get.call_count, 1)
        self.assertEqual(self.transport.get.call_args.kwargs["params"]["api_key"], "test-key")

    def test_metals_key_loads_from_local_toml_and_environment_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "metals.toml"
            config.write_text('api_key = "file-key"\n')
            reader = PublicQuotes(self.transport, config)
            self.addCleanup(reader.close)
            with patch.dict("os.environ", {}, clear=True):
                self.assertEqual(reader._metals_api_key(), "file-key")
            with patch.dict("os.environ", {"METALS_DEV_API_KEY": "env-key"}):
                self.assertEqual(reader._metals_api_key(), "env-key")

    def test_metals_separate_timestamps_partial_failure_and_next_message(self):
        gold = Item("gold", "黄金", symbol="gold", provider="metalsdev", currency="CNY/g")
        fx = Item("usd", "美元汇率", symbol="USD/CNY", provider="metalsdev", currency="CNY")
        old = NOW - timedelta(seconds=301)
        cases = (
            ({"metal": NOW.isoformat(), "currency": (NOW - timedelta(seconds=90)).isoformat()}, "0.125", True, True),
            ({"metal": old.isoformat(), "currency": NOW.isoformat()}, "0.125", False, True),
            ({"currency": NOW.isoformat()}, "0.125", False, True),
            ({"metal": NOW.isoformat(), "currency": old.isoformat()}, "0.125", False, False),
            ({"metal": NOW.isoformat(), "currency": NOW.isoformat()}, "0", False, False),
        )
        for stamps, cny, gold_ok, fx_ok in cases:
            with self.subTest(stamps=stamps, cny=cny), patch.dict("os.environ", {"METALS_DEV_API_KEY": "test-key"}):
                reader = PublicQuotes(self.transport)
                self.transport.reset_mock()
                self.transport.get.return_value.json.return_value = {
                    "status": "success", "currency": "USD", "unit": "toz",
                    "timestamps": stamps, "metals": {"gold": "2000"}, "currencies": {"CNY": cny},
                }
                self.assertEqual(reader.read(gold, NOW) is not None, gold_ok)
                self.assertEqual(reader.read(fx, NOW) is not None, fx_ok)
                self.assertEqual(self.transport.get.call_count, 1)
                reader.read(gold, NOW + timedelta(days=1))
                self.assertEqual(self.transport.get.call_count, 2)

    def test_metals_legacy_timestamp_and_rejects_wrong_units(self):
        item = Item("usd", "美元汇率", symbol="USD/CNY", provider="metalsdev", currency="CNY")
        payload = {"status": "success", "currency": "USD", "unit": "toz", "timestamp": NOW.isoformat(),
                   "metals": {"gold": "2000"}, "currencies": {"CNY": "0.125"}}
        self.transport.get.return_value.json.return_value = payload
        with patch.dict("os.environ", {"METALS_DEV_API_KEY": "test-key"}):
            self.assertEqual(self.reader.read(item, NOW).price, Decimal(8))
            payload["unit"] = "g"
            self.assertIsNone(self.reader.read(item, NOW + timedelta(seconds=1)))

    def test_missing_gold_keeps_a_valid_currency_quote(self):
        payload = {"status": "success", "currency": "USD", "unit": "toz",
                   "timestamps": {"metal": NOW.isoformat(), "currency": (NOW - timedelta(seconds=90)).isoformat()},
                   "metals": {}, "currencies": {"CNY": "0.125"}}
        self.transport.get.return_value.json.return_value = payload
        gold = Item("gold", "黄金", False, "gold", "metalsdev", "CNY/g")
        fx = Item("usd", "美元汇率", False, "USD/CNY", "metalsdev", "CNY")
        with patch.dict("os.environ", {"METALS_DEV_API_KEY": "test-key"}):
            self.assertIsNone(self.reader.read(gold, NOW))
            self.assertEqual(self.reader.read(fx, NOW).price, Decimal("8"))
        self.assertEqual(self.transport.get.call_count, 1)

    def test_treasury_reads_latest_available_two_year_daily_rate(self):
        self.transport.get.return_value.text = "Date,2 Yr,10 Yr\n12/07/2026,3.50,4.20\n12/08/2026,3.55,4.25\n"
        item = Item("treasury", "美国 2 年期国债", False, "2 Yr", "treasury", "%")
        result = self.reader.read(item, NOW)
        self.assertEqual(result.price, Decimal("3.55"))
        self.assertEqual(result.at.date().isoformat(), "2026-12-08")

    def test_treasury_accepts_zero_or_negative_yield_values(self):
        self.transport.get.return_value.text = "Date,2 Yr\n12/08/2026,-0.05\n"
        item = Item("treasury", "美国 2 年期国债", False, "2 Yr", "treasury", "%")
        self.assertEqual(self.reader.read(item, NOW).price, Decimal("-0.05"))


class DailyDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "notifications.sqlite3"
        self.channel = Mock()
        self.channel.send.return_value = "receipt"
        self.service = NotificationService(Store(self.path), {"pushover": self.channel})
        self.service.logger = Mock()
        self.service.report = Mock()
        self.reader = Mock(read=Mock(return_value=None))

    def test_due_time_is_local_and_disabled_empty_do_not_fetch(self):
        for config, expected in ((replace(BASE, enabled=False), "disabled"),
                                 (replace(BASE, items=()), "empty"),
                                 (replace(BASE, send_time=time(10)), "not_due")):
            self.assertEqual(queue_daily(config, self.service, self.reader, NOW), expected)
        self.reader.read.assert_not_called()
        self.assertEqual(queue_daily(BASE, self.service, self.reader, NOW.replace(hour=0)), "queued")

    def test_restart_and_config_changes_never_create_second_notice_for_day(self):
        self.assertEqual(queue_daily(BASE, self.service, self.reader, NOW), "queued")
        restarted = NotificationService(Store(self.path), {"pushover": self.channel})
        self.assertEqual(queue_daily(replace(BASE, items=(replace(STOCK, focus=True),)), restarted,
                                     self.reader, NOW, force=True), "already_queued")
        self.assertEqual(queue_daily(BASE, restarted, self.reader, NOW + timedelta(days=1)), "queued")
        self.assertEqual(len(restarted.store.rows()), 2)
        self.assertEqual(self.reader.read.call_count, 2)

    def test_unknown_delivery_retries_original_message(self):
        queue_daily(BASE, self.service, self.reader, NOW)
        self.channel.send.side_effect = [DeliveryError("network_error", True), "receipt"]
        self.service.process_once("pushover", NOW.timestamp())
        first = self.channel.send.call_args.args[0]
        self.service.process_once("pushover", NOW.timestamp() + 5)
        self.assertEqual(self.channel.send.call_args.args[0], first)
        self.assertEqual(self.service.store.rows()[0]["status"], "accepted")

    def test_storage_failure_does_not_mark_day_complete(self):
        with patch.object(self.service.store, "enqueue", side_effect=RuntimeError("disk failure")):
            with self.assertRaises(RuntimeError):
                queue_daily(BASE, self.service, self.reader, NOW)
        self.assertEqual(self.service.store.rows(), [])
        self.assertEqual(queue_daily(BASE, self.service, self.reader, NOW), "queued")

    def test_force_only_bypasses_time_and_never_bypasses_disabled(self):
        self.assertEqual(queue_daily(replace(BASE, send_time=time(22)), self.service, self.reader, NOW,
                                     force=True), "queued")
        self.assertEqual(queue_daily(replace(BASE, enabled=False), self.service, self.reader, NOW,
                                     force=True), "disabled")

    def test_end_of_day_expiry_and_dst_identity(self):
        late = NOW.replace(hour=15, minute=59, second=50)
        notice = make_notice(BASE, "body", late)
        self.assertEqual(notice.expires_at - notice.created_at, 10)
        ny = replace(BASE, timezone=ZoneInfo("America/New_York"))
        first = datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
        self.assertEqual(make_notice(ny, "", first).event_id,
                         make_notice(ny, "", first + timedelta(hours=1)).event_id)

    def test_generation_crossing_midnight_is_discarded(self):
        start = NOW.replace(hour=15, minute=59, second=59)
        end = start + timedelta(seconds=3)
        with patch("quant_trader.notifications.daily_digest.datetime") as clock:
            clock.now.side_effect = [start, end]
            clock.combine = datetime.combine
            clock.min = datetime.min
            self.assertEqual(queue_daily(BASE, self.service, self.reader), "date_changed")
        self.assertEqual(self.service.store.rows(), [])

    def test_dashboard_is_read_only_and_escapes_user_text(self):
        missing = self.path.parent / "missing.sqlite3"
        self.assertIn("尚未生成", render_section(missing))
        self.assertFalse(missing.exists())
        item = Item("ipo", "<script>alert(1)</script>", event="Event")
        queue_daily(replace(BASE, items=(item,)), self.service, self.reader, NOW)
        html = render_section(self.path)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("待发送", html)
        self.assertEqual(latest(self.path)[0].title, "每日通知")

    def test_preview_never_builds_sender_or_queues(self):
        args = SimpleNamespace(action="preview", config="unused", offline=True)
        with patch("quant_trader.notifications.daily_digest.load_digest", return_value=BASE), \
             patch("quant_trader.notifications.daily_digest.build_service") as build, \
             patch("builtins.print"):
            self.assertEqual(run(args), 0)
        build.assert_not_called()
        self.assertEqual(self.service.store.rows(), [])

    def manual_run(self, service=None, price="123.99", extra_items=()):
        args = SimpleNamespace(action="send", config="unused", offline=False,
                               notification_config=None, wait=3)
        channel_settings = Settings(self.path, "test", 300, {})
        sender = service or NotificationService(Store(self.path), {"pushover": self.channel})
        with patch("quant_trader.notifications.daily_digest.load_digest",
                   return_value=replace(BASE, enabled=False, items=(STOCK, *extra_items))), \
             patch("quant_trader.notifications.daily_digest.load_settings", return_value=channel_settings), \
             patch("quant_trader.notifications.daily_digest.build_service", return_value=sender), \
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

    def test_manual_send_works_with_existing_sender_and_ignores_other_failure(self):
        old = make_notice(BASE, "old", NOW)
        self.service.publish(old)
        self.service.store.finish(old.event_id, "pushover", "failed", NOW.timestamp(), error="old_error")
        self.service.start()
        self.addCleanup(self.service.close)
        local = Mock()
        candidate = NotificationService(Store(self.path), {"pushover": local})
        self.assertEqual(self.manual_run(service=candidate), 0)
        self.channel.send.assert_called_once()
        local.send.assert_not_called()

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

    def test_manual_storage_failure_does_not_report_success_or_send(self):
        candidate = NotificationService(Store(self.path, capacity=0), {"pushover": self.channel})
        with patch.object(candidate, "report"):
            self.assertEqual(self.manual_run(service=candidate), 2)
        self.channel.send.assert_not_called()
        self.assertEqual(self.service.store.rows(), [])

    def test_manual_reports_failed_later_part(self):
        self.channel.send.side_effect = ["receipt", DeliveryError("bad_token")]
        extra = Item("ipo", "长公司", event="事项" * 700)
        self.assertEqual(self.manual_run(extra_items=(extra,)), 1)
        statuses = [r["status"] for r in self.service.store.rows()]
        self.assertIn("accepted", statuses)
        self.assertIn("failed", statuses)


if __name__ == "__main__":
    unittest.main()
