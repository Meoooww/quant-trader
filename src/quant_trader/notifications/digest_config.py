"""User-maintained daily lists; no instrument classification or selection."""
from dataclasses import dataclass
from datetime import time
from pathlib import Path
import re
import tomllib
from zoneinfo import ZoneInfo

from quant_trader.runtime_paths import ROOT
from quant_trader.data.ipo_calendar import SOURCES

DEFAULT_CONFIG = ROOT / "configs/local/daily-digest.toml"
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


def load_digest(path=DEFAULT_CONFIG):
    with Path(path).open("rb") as source:
        raw = tomllib.load(source)
    unknown = set(raw) - {"enabled", "send_time", "timezone", "ipo_calendar", *CATEGORIES}
    if unknown:
        raise ValueError(f"未知配置字段：{', '.join(sorted(unknown))}")
    enabled = raw.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("enabled 必须是布尔值")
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
            if not isinstance(row, dict) or set(row) - allowed:
                raise ValueError(f"{category} 含未知字段或无效条目")
            focus = row.get("focus", False)
            if type(focus) is not bool:
                raise ValueError("focus 必须是布尔值")
            name = _text(row, "name")
            if category == "ipo":
                items.append(Item(category, name, focus, event=_text(row, "event")))
                continue
            decimal_places = row.get("decimal_places", 0)
            if type(decimal_places) is not int or not 0 <= decimal_places <= 18:
                raise ValueError(f"{category}.decimal_places 必须是 0–18 的整数")
            provider = _text(row, "provider")
            if category == "gold":
                symbol, currency = "gold", "CNY/g"
                if provider != "metalsdev":
                    raise ValueError("gold.provider 必须是 metalsdev")
            elif category == "usd":
                symbol, currency = "USD/CNY", "CNY"
                if provider != "metalsdev":
                    raise ValueError("usd.provider 必须是 metalsdev")
            elif category == "treasury":
                symbol, currency = "DGS2" if provider == "fred" else "2 Yr", "%"
                if provider not in {"treasury", "fred"}:
                    raise ValueError("treasury.provider 必须是 treasury 或 fred")
            else:
                symbol = _text(row, "symbol")
                currency = "" if category == "indices" else _text(row, "currency")
            if category not in {"gold", "usd", "treasury"} and provider not in {"yahoo", "okx", "opend", "fred"}:
                raise ValueError("provider 仅支持 yahoo、okx、opend 或 fred")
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
    if "ipo_calendar" in raw:
        section = raw["ipo_calendar"]
        fields = {"markets", "days_back", "days_ahead", "max_per_market", "focus"}
        if not isinstance(section, dict) or set(section) - fields:
            raise ValueError("ipo_calendar 含未知配置字段")
        markets = section.get("markets", ["HK", "CN", "US"])
        if not isinstance(markets, list) or any(not isinstance(m, str) or m not in SOURCES for m in markets):
            raise ValueError("ipo_calendar.markets 只支持 HK、CN、US")
        if len(markets) != len(set(markets)):
            raise ValueError("ipo_calendar.markets 不能重复")
        bounds = {"days_back": (7, 0, 31), "days_ahead": (14, 0, 31), "max_per_market": (2, 1, 20)}
        values = {}
        for field, (default, low, high) in bounds.items():
            value = section.get(field, default)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"ipo_calendar.{field} 必须介于 {low}–{high}")
            values[field] = value
        focus = section.get("focus", [])
        if not isinstance(focus, list) or any(not isinstance(s, str) or not re.fullmatch(r"(?:HK|CN|US):[A-Za-z0-9.^-]+", s) for s in focus):
            raise ValueError("ipo_calendar.focus 必须是 HK:代码、CN:代码或 US:代码的列表")
        calendar = IpoCalendarSettings(tuple(markets), **values, focus=tuple(focus))
    return DigestSettings(enabled, send_time, timezone, tuple(items), calendar)
