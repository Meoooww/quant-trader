"""Public indicative quotes for the daily digest, never execution prices."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote as urlquote

import requests

from quant_trader.monitoring.runtime_log import get_logger


@dataclass(frozen=True)
class Quote:
    price: Decimal
    currency: str
    at: datetime
    source: str
    close: bool = False


def _price(value):
    result = Decimal(str(value))
    if not result.is_finite() or result <= 0:
        raise ValueError("invalid price")
    return result


def _stamp(value, now):
    at = datetime.fromtimestamp(float(value), timezone.utc)
    if at.timestamp() <= 0 or (at - now).total_seconds() > 60:
        raise ValueError("invalid quote timestamp")
    return at


class PublicQuotes:
    def __init__(self, session=None):
        self.session = session or requests.Session()

    def read(self, item, now):
        try:
            if item.provider == "okx":
                response = self.session.get("https://www.okx.com/api/v5/market/ticker",
                                            params={"instId": item.symbol}, timeout=5)
                response.raise_for_status()
                data = response.json()
                if data["code"] != "0" or len(data["data"]) != 1:
                    raise ValueError("ticker unavailable")
                row = data["data"][0]
                if row["instId"] != item.symbol:
                    raise ValueError("symbol mismatch")
                return Quote(_price(row["last"]), item.currency,
                             _stamp(float(row["ts"]) / 1000, now), "OKX")
            response = self.session.get(
                "https://query1.finance.yahoo.com/v8/finance/chart/" + urlquote(item.symbol, safe=""),
                params={"interval": "1d", "range": "5d"},
                headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
            response.raise_for_status()
            data = response.json()["chart"]
            if data.get("error"):
                raise ValueError("chart unavailable")
            meta = data["result"][0]["meta"]
            if meta["symbol"].casefold() != item.symbol.casefold():
                raise ValueError("symbol mismatch")
            currency = meta.get("currency", "")
            if item.category != "indices" and currency != item.currency:
                raise ValueError("currency mismatch")
            at = _stamp(meta["regularMarketTime"], now)
            # Only pair regularMarketPrice with its own timestamp. Never assign
            # today's timestamp to previousClose or use unlabelled extended hours.
            session = meta.get("currentTradingPeriod", {}).get("regular", {})
            start, end = session.get("start"), session.get("end")
            closed = False
            if item.category != "crypto" and start is not None and end is not None:
                closed = at.timestamp() < start or (now.timestamp() >= end and at.timestamp() <= end)
            return Quote(_price(meta["regularMarketPrice"]), currency, at, "Yahoo", closed)
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError,
                AttributeError, InvalidOperation, OverflowError, OSError) as exc:
            get_logger().warning("DAILY_DIGEST_QUOTE %s %s %s", item.provider, item.symbol,
                                 type(exc).__name__)
            return None

    def close(self):
        self.session.close()
