"""Local assumptions for IPO estimates, separate from provider credentials."""
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
import re
from pathlib import Path
from quant_trader.settings import API_CONFIG, DEFAULT_CONFIG, section as config_section, table, boolean, integer, string_list
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo





def number(value, name="数值", minimum=None, maximum=None):
    try:
        if isinstance(value, bool):
            raise ValueError
        result = Decimal(str(value).replace(",", ""))
        if not result.is_finite() or (minimum is not None and result < minimum) or (maximum is not None and result > maximum):
            raise ValueError
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{name} 无效") from None


def positive(value, name="数值"):
    result = number(value, name, 0)
    if result == 0:
        raise ValueError(f"{name} 必须大于零")
    return result


@dataclass(frozen=True)
class IpoSettings:
    raw: dict
    enabled: bool
    send_time: time
    timezone: ZoneInfo
    markets: tuple
    codes: tuple
    proxy: str
    days_ahead: int
    margin_max_age_hours: Decimal
    quote_max_age_hours: Decimal
    poll_seconds: int
    rules: dict
    valuation: dict = field(default_factory=dict)
    api_config: Path = API_CONFIG


def load_ipo(path=DEFAULT_CONFIG):
    raw = config_section("ipo", path, required=True)
    allowed = {"account", "fees", "financing", "trading_fees", "watch", "stocks", "valuation"}
    table(raw, allowed, "ipo")
    valuation = raw.get("valuation", {})
    if "valuation" in raw:
        if isinstance(valuation, dict) and valuation.get("mode") == "peer_median":
            table(valuation, {"mode", "peer_count", "cap_ratio", "min_peers"}, "ipo.valuation")
            count = integer(valuation.get("peer_count", 10), "peer_count", 3, 50)
            ratio = positive(valuation.get("cap_ratio", 2), "cap_ratio")
            if ratio <= 1:
                raise ValueError("cap_ratio 必须大于 1")
            minimum = integer(valuation.get("min_peers", 3), "min_peers", 3, count)
            valuation = {"mode": "peer_median", "peer_count": count, "cap_ratio": ratio, "min_peers": minimum}
        elif not isinstance(valuation, dict) or set(valuation) != {"pe", "ps"}:
            raise ValueError("统一估值配置必须且只能包含 pe、ps")
        else:
            valuation = {key: positive(value, key) for key, value in valuation.items()}
    fields = {
        "account": {"currency", "capital_hkd"},
        "fees": {"cash_subscription_hkd", "financing_subscription_hkd"},
        "financing": {"total_leverage", "annual_interest_rate", "interest_days", "max_loan_hkd"},
        "trading_fees": {"buy_rate", "sell_rate", "sell_fixed_hkd"},
    }
    for section, keys in fields.items():
        table(raw.get(section), keys, "ipo." + section)
    if raw["account"].get("currency") != "HKD":
        raise ValueError("IPO 预算币种必须是 HKD")
    positive(raw["account"].get("capital_hkd"), "capital_hkd")
    for key in fields["fees"]:
        number(raw["fees"].get(key), key, 0)
    for key in fields["trading_fees"]:
        number(raw["trading_fees"].get(key), key, 0, 1 if key.endswith("rate") else None)
    financing = raw["financing"]
    positive(financing.get("total_leverage"), "total_leverage")
    if number(financing["total_leverage"]) < 1:
        raise ValueError("total_leverage 不能小于 1")
    number(financing.get("annual_interest_rate"), "annual_interest_rate", 0, 1)
    number(financing.get("interest_days"), "interest_days", 0, 365)
    if "max_loan_hkd" in financing:
        number(financing["max_loan_hkd"], "max_loan_hkd", 0)
    watch = table(raw.get("watch", {}), {"enabled", "send_time", "timezone", "markets", "codes", "days_ahead",
                 "margin_max_age_hours", "quote_max_age_hours", "poll_seconds"}, "watch")
    enabled = boolean(watch.get("enabled", False), "watch.enabled")
    clock = watch.get("send_time", "11:00")
    if not isinstance(clock, str) or not re.fullmatch(r"\d{2}:\d{2}", clock):
        raise ValueError("watch.send_time 必须是 HH:MM")
    markets = string_list(watch.get("markets", ["HK"]), "watch.markets", choices={"HK", "US", "CN"}, unique=True, nonempty=True)
    codes = string_list(watch.get("codes", []), "watch.codes", pattern=r"\d{5}", unique=True)
    api_config = Path(path).with_name("api.toml")
    proxy = config_section("providers.cibo", api_config).get("proxy", "")
    if not isinstance(proxy, str) or (proxy and (urlsplit(proxy).scheme not in {"http", "https"} or not urlsplit(proxy).hostname)):
        raise ValueError("api.toml providers.cibo.proxy 必须是 HTTP 代理地址或空字符串")
    days = integer(watch.get("days_ahead", 31), "days_ahead", 1, 90)
    poll = integer(watch.get("poll_seconds", 300), "poll_seconds", 30, 3600)
    rules = raw.get("stocks", {})
    if not isinstance(rules, dict):
        raise ValueError("stocks 必须是按股票代码组织的配置表")
    rule_fields = {"methods", "pe_range", "ps_range", "pe_peers", "a_symbol", "ah_peers", "ah_discount_range",
                   "financial_year", "reallocated_shares", "allocation_note", "a_share_ratio", "b_to_a_demand_ratio",
                   "application_shares", "risk_reviewed", "note", "hkd_per_cny", "fx_as_of"}
    for code, rule in rules.items():
        if not re.fullmatch(r"\d{5}", code) or not isinstance(rule, dict) or set(rule) - rule_fields:
            raise ValueError("stocks 代码或字段无效")
        string_list(rule.get("methods", []), f"{code}.methods", choices={"pe", "ps", "ah"}, unique=True)
        for key in ("pe_range", "ps_range", "ah_discount_range"):
            if key in rule:
                values = rule[key]
                if not isinstance(values, list) or len(values) != 2:
                    raise ValueError(f"{key} 需填写 [下限, 上限]")
                low, high = [number(x, key) for x in values]
                if low > high or (key == "ah_discount_range" and not 0 <= low <= high < 1) or (key != "ah_discount_range" and low <= 0):
                    raise ValueError(f"{key} 区间无效")
        for key in ("allocation_note", "note"):
            if key in rule and (not isinstance(rule[key], str) or len(rule[key]) > 200 or any(ord(c) < 32 for c in rule[key])):
                raise ValueError(f"{key} 需为 200 字以内的单行文字")
        boolean(rule.get("risk_reviewed", False), "risk_reviewed")
        for key in ("financial_year", "application_shares", "reallocated_shares"):
            integer(rule.get(key, 0), key)
        if rule.get("reallocated_shares", 0) and not rule.get("allocation_note"):
            raise ValueError("填写调拨股数时需同时填写 allocation_note 来源或情景说明")
        if "a_share_ratio" in rule:
            positive(rule["a_share_ratio"], "a_share_ratio")
            number(rule["a_share_ratio"], "a_share_ratio", 0, 1)
        if "b_to_a_demand_ratio" in rule:
            positive(rule["b_to_a_demand_ratio"], "b_to_a_demand_ratio")
        string_list(rule.get("pe_peers", []), "pe_peers", pattern=r"HK\.\d{5}")
        if "a_symbol" in rule and (not isinstance(rule["a_symbol"], str) or not re.fullmatch(r"(?:SH|SZ)\.\d{6}", rule["a_symbol"])):
            raise ValueError("a_symbol 需为 SH/SZ.六位代码")
        if not isinstance(rule.get("ah_peers", []), list):
            raise ValueError("ah_peers 需为列表")
        for peer in rule.get("ah_peers", []):
            if (not isinstance(peer, dict) or set(peer) != {"a", "h"}
                    or not all(isinstance(v, str) for v in peer.values())
                    or not re.fullmatch(r"(?:SH|SZ)\.\d{6}", peer["a"])
                    or not re.fullmatch(r"HK\.\d{5}", peer["h"])):
                raise ValueError("ah_peers 需含 a、h 行情代码")
        if "hkd_per_cny" in rule:
            positive(rule["hkd_per_cny"], "hkd_per_cny")
            if not rule.get("fx_as_of"):
                raise ValueError("手动汇率需填写 fx_as_of")
            try:
                if datetime.fromisoformat(rule["fx_as_of"]).tzinfo is None:
                    raise ValueError
            except (ValueError, TypeError):
                raise ValueError("fx_as_of 必须是带时区的 ISO 日期时间字符串") from None
    zone = watch.get("timezone", "Asia/Shanghai")
    if not isinstance(zone, str):
        raise ValueError("timezone 必须是时区名称")
    return IpoSettings(raw, enabled, time.fromisoformat(clock), ZoneInfo(zone),
                       tuple(markets), tuple(codes), proxy, days,
                       positive(watch.get("margin_max_age_hours", 24), "margin_max_age_hours"),
                       positive(watch.get("quote_max_age_hours", 120), "quote_max_age_hours"), poll, rules, valuation, api_config)
