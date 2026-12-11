from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock
import tempfile

from quant_trader.data.opend import OpenD, OpenDQueryError
from quant_trader.data.digest_quotes import PublicQuotes
from quant_trader.notifications.digest_config import Item, load_digest


class OpenDTest(TestCase):
    def test_lazy_bounded_connection_reuse_errors_and_close(self):
        factory = Mock()
        context = factory.return_value
        client = OpenD(factory)
        factory.assert_not_called()
        frame = Mock()
        frame.to_dict.return_value = [{"code": "HK.01234"}]
        context.get_ipo_list.return_value = (0, frame)
        self.assertEqual(client.ipos("HK"), [{"code": "HK.01234"}])
        context.set_sync_query_connect_timeout.assert_called_once_with(4)
        self.assertTrue(factory.call_args.kwargs["is_async_connect"])
        context.get_market_snapshot.return_value = (-1, "暂无美股行情权限")
        with self.assertRaisesRegex(OpenDQueryError, "暂无美股行情权限"):
            client.snapshot("US.NVDA")
        factory.assert_called_once()
        client.close()
        client.close()
        context.close.assert_called_once()

    def test_quote_uses_market_timezone_including_dst(self):
        opend = Mock()
        reader = PublicQuotes(Mock(), opend=opend)
        item = Item("stocks", "NVDA", symbol="US.NVDA", provider="opend", currency="USD")
        for raw, utc, now in (("2026-12-09 16:00:00", "2026-12-09T21:00:00+00:00", "2026-12-10T03:00:00+00:00"),
                              ("2026-07-09 16:00:00", "2026-07-09T20:00:00+00:00", "2026-07-10T03:00:00+00:00")):
            opend.snapshot.return_value = [dict(code=item.symbol, last_price=132.82, update_time=raw)]
            quote = reader.read(item, datetime.fromisoformat(now))
            self.assertEqual(quote.at.isoformat(), utc)
            self.assertEqual(quote.price, Decimal("132.82"))
            self.assertEqual(quote.source, "富途 OpenD")
        reader.session.get.assert_not_called()

    def test_invalid_or_failed_quote_never_falls_back_to_yahoo(self):
        now = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
        opend = Mock()
        reader = PublicQuotes(Mock(), opend=opend)
        item = Item("stocks", "腾讯", symbol="HK.00700", provider="opend", currency="HKD")
        row = dict(code=item.symbol, last_price=350, update_time="2026-12-09 16:00:00")
        for rows in ([], [row, row], [dict(row, code="HK.01810")], [dict(row, last_price=0)],
                     [dict(row, last_price="NaN")], [dict(row, update_time="2026-12-11 16:00:00")]):
            opend.snapshot.return_value = rows
            self.assertIsNone(reader.read(item, now))
        opend.snapshot.return_value = [row]
        self.assertIsNone(reader.read(replace(item, currency="USD"), now))
        opend.snapshot.side_effect = OpenDQueryError("Connect timeout")
        self.assertIsNone(reader.read(item, now))
        reader.session.get.assert_not_called()

    def test_config_accepts_explicit_codes_and_rejects_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            base = 'send_time="11:00"\ntimezone="Asia/Shanghai"\n[[stocks]]\nname="腾讯"\nprovider="opend"\n'
            path.write_text(base + 'symbol="HK.00700"\ncurrency="HKD"')
            self.assertEqual(load_digest(path).items[0].symbol, "HK.00700")
            for symbol, currency in (("0700.HK", "HKD"), ("HK.00700", "USD"), ("NVDA", "USD")):
                path.write_text(base + f'symbol="{symbol}"\ncurrency="{currency}"')
                with self.assertRaises(ValueError):
                    load_digest(path)
