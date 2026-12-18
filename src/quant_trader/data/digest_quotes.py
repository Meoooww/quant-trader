"""Public indicative quotes for the daily digest, never execution prices."""
from dataclasses import dataclass
import csv, os
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from quant_trader.validation import dec as _number, positive as _price, reject_if
from quant_trader.settings import API_CONFIG, section
from urllib.parse import quote as urlquote
from zoneinfo import ZoneInfo

import requests

from quant_trader.monitoring.runtime_log import get_logger
from .opend import OpenD, OpenDQueryError


@dataclass(frozen=True)
class Quote:
    price: Decimal
    currency: str
    at: datetime
    source: str
    close: bool = False


def _stamp(value, now):
    at = datetime.fromtimestamp(float(value), timezone.utc)
    reject_if(at.timestamp() <= 0 or (at - now).total_seconds() > 60, "invalid quote timestamp")
    return at


def _metals_stamp(value, now):
    at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    reject_if(at.tzinfo is None or not -60 <= (now - at).total_seconds() <= 300, "invalid or stale Metals.Dev timestamp")
    return at


class PublicQuotes:
    def __init__(self, session=None, config=API_CONFIG, opend=None):
        self.session, self.config = session or requests.Session(), Path(config)
        self._metals = self._metals_at = None
        self.opend = opend or OpenD(config=config)

    def _fred(self, item, now):
        api_key = self._api_key("fred", "FRED_API_KEY")
        reject_if(item.symbol not in {"NASDAQCOM", "DGS2"}, "Unsupported FRED series")
        zone = ZoneInfo("America/New_York")
        today = now.astimezone(zone).date()
        start = today - timedelta(days=14)
        response = self.session.get("https://api.stlouisfed.org/fred/series/observations",
                                    params={"api_key": api_key, "series_id": item.symbol,
                                            "file_type": "json", "sort_order": "desc", "limit": 30,
                                            "observation_start": start.isoformat(),
                                            "observation_end": today.isoformat()}, timeout=(3, 8))
        response.raise_for_status()
        rows = response.json()["observations"]
        latest = None
        for row in rows:
            # FRED uses '.' for weekends, holidays and other missing values.
            if row["value"] == ".": continue
            day = datetime.strptime(row["date"], "%Y-%m-%d").date()
            reject_if(not start <= day <= today, "FRED observation date invalid or stale")
            value = _price(row["value"]) if item.symbol == "NASDAQCOM" else _number(row["value"])
            if latest is None or day > latest[0]:
                latest = (day, value)
        reject_if(latest is None, "FRED observations unavailable")
        day, value = latest
        return Quote(value, "points" if item.symbol == "NASDAQCOM" else "%",
                     datetime.combine(day, datetime.min.time(), zone), "FRED", True)

    def _opend_quote(self, item, now):
        rows = self.opend.snapshot(item.symbol)
        reject_if(len(rows) != 1 or rows[0]["code"] != item.symbol, "OpenD snapshot symbol mismatch")
        row = rows[0]
        market = item.symbol.split(".", 1)[0]
        currency = {"US": "USD", "HK": "HKD", "SH": "CNY", "SZ": "CNY"}[market]
        reject_if(item.category != "indices" and currency != item.currency, "OpenD snapshot currency mismatch")
        zone = ZoneInfo("America/New_York" if market == "US" else "Asia/Shanghai")
        at = datetime.strptime(row["update_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone)
        at = _stamp(at.timestamp(), now)
        return Quote(_price(row["last_price"]), currency, at, "富途 OpenD")

    def _api_key(self, provider, env):
        key = os.environ.get(env, "").strip()
        if not key:
            config = section(f"providers.{provider}", self.config)
            reject_if(provider == "metals" and set(config) != {"api_key"}, "Metals.Dev config must contain only api_key")
            key = config.get("api_key")
        reject_if(not isinstance(key, str) or not key.strip(), f"{provider} API key is not configured")
        return key.strip()

    def _metals_latest(self, now):
        if self._metals is not None and self._metals_at == now: return self._metals
        # Share failures as well as successes within this message, not across days.
        self._metals, self._metals_at = {"gold": None, "USD/CNY": None}, now
        api_key = self._api_key("metals", "METALS_DEV_API_KEY")
        response = self.session.get(
            "https://api.metals.dev/v1/latest",
            params={"api_key": api_key, "currency": "USD", "unit": "toz"},
            headers={"Accept": "application/json"}, timeout=5)
        response.raise_for_status()
        data = response.json()
        reject_if(data.get("status") != "success", "Metals.Dev rates unavailable")
        reject_if(data.get("currency") != "USD" or data.get("unit") != "toz", "Metals.Dev currency or unit mismatch")
        stamps = data.get("timestamps", {})
        currency_at = _metals_stamp(stamps.get("currency", data.get("timestamp")), now)
        usd_cny = Decimal(1) / _price(data["currencies"]["CNY"])
        gold = None
        try:
            metal_at = _metals_stamp(stamps.get("metal", data.get("timestamp")), now)
            gold_usd_toz = _price(data["metals"]["gold"])
            gold_cny_gram = gold_usd_toz * usd_cny / Decimal("31.1034768")
            gold = Quote(gold_cny_gram, "CNY/g", min(metal_at, currency_at), "Metals.Dev")
        except (KeyError, ValueError, TypeError, AttributeError, InvalidOperation):
            pass
        self._metals = {"gold": gold, "USD/CNY": Quote(usd_cny, "CNY", currency_at, "Metals.Dev")}
        return self._metals

    def _treasury(self, now):
        url = f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{now.year}/all"
        response = self.session.get(url, params={"type": "daily_treasury_yield_curve"}, timeout=5)
        response.raise_for_status()
        rows = csv.DictReader(StringIO(response.text))
        today, latest = now.date(), None
        for row in rows:
            try:
                date, value = datetime.strptime(row["Date"], "%m/%d/%Y").date(), _number(row["2 Yr"])
            except (KeyError, ValueError, TypeError, InvalidOperation):
                continue
            if date <= today and (latest is None or date > latest[0]):
                latest = (date, value)
        reject_if(latest is None, "Treasury 2-year yield unavailable")
        date, value = latest
        return Quote(value, "%", datetime.combine(date, datetime.min.time(), timezone.utc), "U.S. Treasury", True)

    def read(self, item, now):
        try:
            if item.provider == "fred": return self._fred(item, now)
            if item.provider == "opend": return self._opend_quote(item, now)
            if item.provider == "metalsdev": return self._metals_latest(now)[item.symbol]
            if item.provider == "treasury": return self._treasury(now)
            if item.provider == "okx":
                response = self.session.get("https://www.okx.com/api/v5/market/ticker",
                                            params={"instId": item.symbol}, timeout=5)
                response.raise_for_status()
                data = response.json()
                reject_if(data["code"] != "0" or len(data["data"]) != 1, "ticker unavailable")
                row = data["data"][0]
                reject_if(row["instId"] != item.symbol, "symbol mismatch")
                return Quote(_price(row["last"]), item.currency, _stamp(float(row["ts"]) / 1000, now), "OKX")
            response = self.session.get(
                "https://query1.finance.yahoo.com/v8/finance/chart/" + urlquote(item.symbol, safe=""),
                params={"interval": "1d", "range": "5d"},
                headers={"User-Agent": "Mozilla/5.0"}, timeout=5)
            response.raise_for_status()
            data = response.json()["chart"]
            reject_if(data.get("error"), "chart unavailable")
            meta = data["result"][0]["meta"]
            reject_if(meta["symbol"].casefold() != item.symbol.casefold(), "symbol mismatch")
            currency = meta.get("currency", "")
            reject_if(item.category != "indices" and currency != item.currency, "currency mismatch")
            at = _stamp(meta["regularMarketTime"], now)
            # Only pair regularMarketPrice with its own timestamp. Never assign
            # today's timestamp to previousClose or use unlabelled extended hours.
            session = meta.get("currentTradingPeriod", {}).get("regular", {})
            start, end = session.get("start"), session.get("end")
            closed = False
            if item.category != "crypto" and start is not None and end is not None:
                closed = at.timestamp() < start or (now.timestamp() >= end and at.timestamp() <= end)
            return Quote(_price(meta["regularMarketPrice"]), currency, at, "Yahoo", closed)
        except (requests.RequestException, OpenDQueryError, ImportError, ValueError, KeyError, TypeError, IndexError,
                AttributeError, InvalidOperation, OverflowError, OSError) as exc:
            # API URLs can contain keys; only OpenD's key-free SDK errors are expanded.
            detail = f": {exc}" if isinstance(exc, OpenDQueryError) else ""
            get_logger().warning("DAILY_DIGEST_QUOTE %s %s %s%s", item.provider, item.symbol, type(exc).__name__, detail)
            return None

    def close(self):
        self.opend.close()
        self.session.close()
