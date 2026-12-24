"""User-maintained daily lists; no instrument classification or selection."""
from dataclasses import dataclass
from pathlib import Path
import re
from quant_trader.validation import reject_if
from quant_trader.settings import Schedule, DIGEST_CONFIG, IPO_CONFIG, section, table, boolean, integer, string_list, schedule, text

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
class DigestSettings(Schedule):
    items: tuple[Item, ...]
    ipo_calendar: IpoCalendarSettings | None = None

    @property
    def has_content(self):
        return bool(self.items or (self.ipo_calendar and self.ipo_calendar.markets))


def load_digest(path=DIGEST_CONFIG):
    raw = section("", path, required=True)
    table(raw, {"enabled", "send_time", "timezone", "mac_notes", *CATEGORIES}, "daily_digest")
    enabled = boolean(raw.get("enabled", False), "enabled")
    send_time, timezone = schedule(raw, required=True)
    items = []
    for category in CATEGORIES:
        rows = raw.get(category, [])
        reject_if(not isinstance(rows, list), f"{category} 必须是列表")
        allowed = {"name", "focus", "event"} if category == "ipo" else {"name", "focus", "provider", "decimal_places"}
        if category in {"crypto", "indices", "stocks"}:
            allowed.update(("symbol", "currency"))
        for row in rows:
            table(row, allowed, category)
            focus, name = boolean(row.get("focus", False), "focus"), text(row, "name")
            if category == "ipo":
                items.append(Item(category, name, focus, event=text(row, "event")))
                continue
            decimal_places = integer(row.get("decimal_places", 0), category + ".decimal_places", 0, 18)
            provider = text(row, "provider")
            fixed = {"gold": ("gold", "CNY/g", {"metalsdev"}),
                     "usd": ("USD/CNY", "CNY", {"metalsdev"}),
                     "treasury": ("DGS2" if provider == "fred" else "2 Yr", "%", {"treasury", "fred"})}
            if category in fixed:
                symbol, currency, providers = fixed[category]
            else:
                symbol = text(row, "symbol")
                currency = "" if category == "indices" else text(row, "currency")
                providers = {"yahoo", "okx", "opend", "fred"}
            if provider not in providers:
                raise ValueError(f"{category}.provider 只支持 {'、'.join(sorted(providers))}")
            if provider == "fred" and not (category == "treasury" or (category == "indices" and symbol == "NASDAQCOM")):
                raise ValueError("fred 仅支持纳指 NASDAQCOM 和 treasury 两年期收益率")
            if provider == "opend":
                if category not in {"stocks", "indices"} or not re.fullmatch(r"(?:US|HK|SH|SZ)\.[A-Za-z0-9._-]+", symbol):
                    raise ValueError("opend 仅支持 stocks/indices 的市场前缀代码，如 US.NVDA、HK.00700")
                expected = {"US": "USD", "HK": "HKD", "SH": "CNY", "SZ": "CNY"}[symbol.split(".")[0]]
                reject_if(category != "indices" and currency != expected, "currency 必须与 OpenD 证券市场一致")
            if provider == "okx" and (category != "crypto" or not re.fullmatch(r"[A-Z0-9]+-[A-Z0-9]+", symbol)):
                raise ValueError("okx 仅支持 crypto 中的现货代码，如 BTC-USDT")
            reject_if(provider == "okx" and currency != symbol.rsplit("-", 1)[1], "currency 必须与 OKX 交易对的计价币种一致")
            items.append(Item(category, name, focus, symbol, provider, currency, decimal_places=decimal_places))
    calendar = None
    if calendar_config := section("ipo_calendar", Path(path).with_name(IPO_CONFIG.name)):
        fields = {"markets", "days_back", "days_ahead", "max_per_market", "focus"}
        table(calendar_config, fields, "ipo_calendar")
        markets = string_list(calendar_config.get("markets", ["HK", "CN", "US"]), "ipo_calendar.markets", choices=SOURCES, unique=True)
        bounds = {"days_back": (7, 0, 31), "days_ahead": (14, 0, 31), "max_per_market": (2, 1, 20)}
        values = {key: integer(calendar_config.get(key, default), "ipo_calendar." + key, low, high)
                  for key, (default, low, high) in bounds.items()}
        focus = string_list(calendar_config.get("focus", []), "ipo_calendar.focus", pattern=r"(?:HK|CN|US):[A-Za-z0-9.^-]+")
        calendar = IpoCalendarSettings(markets, **values, focus=focus)
    return DigestSettings(enabled, send_time, timezone, tuple(items), calendar)
