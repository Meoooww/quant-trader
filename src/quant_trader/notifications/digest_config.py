"""User-maintained daily lists; no instrument classification or selection."""
from dataclasses import dataclass
from datetime import time
from pathlib import Path
import re
from quant_trader.settings import DIGEST_CONFIG, IPO_CONFIG, section as config_section, table, boolean, integer, string_list
from zoneinfo import ZoneInfo

from quant_trader.data.ipo_calendar import SOURCES

CATEGORIES = ("ipo", "crypto", "gold", "indices", "stocks", "usd", "treasury")


@dataclass(frozen=True)
class Item:
    category: str
    name: str
    focus: bool = False
    symbol: str = ""
    provider: str = ""
    currency: str = ""
    event: str = ""
    decimal_places: int = 0


@dataclass(frozen=True)
class IpoCalendarSettings:
    markets: tuple[str, ...] = ("HK", "CN", "US")
    days_back: int = 7
    days_ahead: int = 14
    max_per_market: int = 2  # Legacy config compatibility; display no longer limits rows.
    focus: tuple[str, ...] = ()


@dataclass(frozen=True)
class DigestSettings:
    enabled: bool
    send_time: time
    timezone: ZoneInfo
    items: tuple[Item, ...]
    ipo_calendar: IpoCalendarSettings | None = None

    @property
    def has_content(self):
        return bool(self.items or (self.ipo_calendar and self.ipo_calendar.markets))


def _text(row, key):
    value = row.get(key)
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError(f"{key} 必须是非空单行文字")
    return value.strip()


def load_digest(path=DIGEST_CONFIG):
    raw = config_section("", path, required=True)
    table(raw, {"enabled", "send_time", "timezone", "mac_notes", *CATEGORIES}, "daily_digest")
    enabled = boolean(raw.get("enabled", False), "enabled")
    clock = _text(raw, "send_time")
    if not re.fullmatch(r"\d{2}:\d{2}", clock):
        raise ValueError("send_time 必须使用 HH:MM 格式")
    send_time = time.fromisoformat(clock)
    timezone = ZoneInfo(_text(raw, "timezone"))
    items = []
    for category in CATEGORIES:
        rows = raw.get(category, [])
        if not isinstance(rows, list):
            raise ValueError(f"{category} 必须是列表")
        for row in rows:
            if category == "ipo":
                allowed = {"name", "focus", "event"}
            elif category in {"gold", "usd", "treasury"}:
                allowed = {"name", "focus", "provider", "decimal_places"}
            else:
                allowed = {"name", "focus", "symbol", "provider", "currency", "decimal_places"}
            table(row, allowed, category)
            focus = boolean(row.get("focus", False), "focus")
            name = _text(row, "name")
            if category == "ipo":
                items.append(Item(category, name, focus, event=_text(row, "event")))
                continue
            decimal_places = integer(row.get("decimal_places", 0), category + ".decimal_places", 0, 18)
            provider = _text(row, "provider")
            fixed = {"gold": ("gold", "CNY/g", {"metalsdev"}),
                     "usd": ("USD/CNY", "CNY", {"metalsdev"}),
                     "treasury": ("DGS2" if provider == "fred" else "2 Yr", "%", {"treasury", "fred"})}
            if category in fixed:
                symbol, currency, providers = fixed[category]
            else:
                symbol = _text(row, "symbol")
                currency = "" if category == "indices" else _text(row, "currency")
                providers = {"yahoo", "okx", "opend", "fred"}
            if provider not in providers:
                raise ValueError(f"{category}.provider 只支持 {'、'.join(sorted(providers))}")
            if provider == "fred" and not (category == "treasury" or (category == "indices" and symbol == "NASDAQCOM")):
                raise ValueError("fred 仅支持纳指 NASDAQCOM 和 treasury 两年期收益率")
            if provider == "opend":
                if category not in {"stocks", "indices"} or not re.fullmatch(r"(?:US|HK|SH|SZ)\.[A-Za-z0-9._-]+", symbol):
                    raise ValueError("opend 仅支持 stocks/indices 的市场前缀代码，如 US.NVDA、HK.00700")
                expected = {"US": "USD", "HK": "HKD", "SH": "CNY", "SZ": "CNY"}[symbol.split(".")[0]]
                if category != "indices" and currency != expected:
                    raise ValueError("currency 必须与 OpenD 证券市场一致")
            if provider == "okx" and (category != "crypto" or not re.fullmatch(r"[A-Z0-9]+-[A-Z0-9]+", symbol)):
                raise ValueError("okx 仅支持 crypto 中的现货代码，如 BTC-USDT")
            if provider == "okx" and currency != symbol.rsplit("-", 1)[1]:
                raise ValueError("currency 必须与 OKX 交易对的计价币种一致")
            items.append(Item(category, name, focus, symbol, provider, currency,
                              decimal_places=decimal_places))
    calendar = None
    calendar_config = config_section("ipo_calendar", Path(path).with_name(Path(IPO_CONFIG).name))
    if calendar_config:
        section = calendar_config
        fields = {"markets", "days_back", "days_ahead", "max_per_market", "focus"}
        table(section, fields, "ipo_calendar")
        markets = string_list(section.get("markets", ["HK", "CN", "US"]), "ipo_calendar.markets", choices=SOURCES, unique=True)
        bounds = {"days_back": (7, 0, 31), "days_ahead": (14, 0, 31), "max_per_market": (2, 1, 20)}
        values = {key: integer(section.get(key, default), "ipo_calendar." + key, low, high)
                  for key, (default, low, high) in bounds.items()}
        focus = string_list(section.get("focus", []), "ipo_calendar.focus", pattern=r"(?:HK|CN|US):[A-Za-z0-9.^-]+")
        calendar = IpoCalendarSettings(markets, **values, focus=focus)
    return DigestSettings(enabled, send_time, timezone, tuple(items), calendar)
