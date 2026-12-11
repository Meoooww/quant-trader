from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

from quant_trader.data.digest_quotes import PublicQuotes
from quant_trader.notifications.digest_config import Item, load_digest


NOW = datetime(2026, 12, 10, 3, tzinfo=timezone.utc)
ITEM = Item("indices", "纳指", symbol="NASDAQCOM", provider="fred")


class FredTest(TestCase):
    def test_holidays_skip_missing_and_use_latest_observation_date(self):
        session = Mock()
        session.get.return_value.json.return_value = {"observations": [
            {"date": "2026-12-09", "value": "."}, {"date": "2026-12-08", "value": "24026.1"}]}
        with patch.dict("os.environ", {"FRED_API_KEY": "test-key"}):
            reader = PublicQuotes(session)
            result = reader.read(ITEM, NOW)
        self.assertEqual(result.price, Decimal("24026.1"))
        self.assertEqual(str(result.at.date()), "2026-12-08")
        self.assertTrue(result.close)
        self.assertEqual(session.get.call_args.kwargs["params"]["series_id"], "NASDAQCOM")

    def test_yield_accepts_zero_and_negative_and_rejects_bad_or_stale_data(self):
        session = Mock()
        reader = PublicQuotes(session)
        item = Item("treasury", "美债", symbol="DGS2", provider="fred", currency="%")
        with patch.dict("os.environ", {"FRED_API_KEY": "test-key"}):
            for value in ("0", "-0.25", "4.2"):
                session.get.return_value.json.return_value = {"observations": [{"date": "2026-12-09", "value": value}]}
                self.assertEqual(reader.read(item, NOW).price, Decimal(value))
            for row in ({"date": "2026-10-01", "value": "4"}, {"date": "2026-12-11", "value": "4"},
                        {"date": "2026-12-09", "value": "NaN"}, {"date": "2026-12-09", "value": "."}):
                session.get.return_value.json.return_value = {"observations": [row]}
                self.assertIsNone(reader.read(item, NOW))

    def test_missing_key_does_not_request_or_log_a_secret(self):
        session = Mock()
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"FRED_API_KEY": ""}):
            path = Path(directory) / "fred.toml"
            path.write_text('api_key=""')
            reader = PublicQuotes(session, fred_config=path)
            self.assertIsNone(reader.read(ITEM, NOW))
            session.get.assert_not_called()

    def test_config_accepts_only_supported_series(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            base = 'send_time="11:00"\ntimezone="Asia/Shanghai"\n'
            path.write_text(base + '[[indices]]\nname="纳指"\nsymbol="NASDAQCOM"\nprovider="fred"\n'
                            '[[treasury]]\nname="美债"\nprovider="fred"')
            self.assertEqual([i.symbol for i in load_digest(path).items], ["NASDAQCOM", "DGS2"])
            path.write_text(path.read_text().replace("NASDAQCOM", "SP500"))
            with self.assertRaises(ValueError):
                load_digest(path)
