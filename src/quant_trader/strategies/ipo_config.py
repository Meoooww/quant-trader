"""Local assumptions for IPO estimates, separate from provider credentials."""
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import tomllib
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from quant_trader.runtime_paths import ROOT


DEFAULT_CONFIG = ROOT / "configs/local/ipo-hk.toml"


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


def load_ipo(path=DEFAULT_CONFIG):
    with Path(path).open("rb") as stream:
        raw = tomllib.load(stream)
    allowed = {"account", "fees", "financing", "trading_fees", "watch", "stocks", "valuation_config"}
    if set(raw) - allowed:
        raise ValueError("IPO 配置含未知顶层字段")
    valuation = {}
    if "valuation_config" in raw:
        filename = raw["valuation_config"]
        if not isinstance(filename, str) or not filename.strip():
            raise ValueError("valuation_config 必须是估值配置文件路径")
        valuation_path = Path(filename)
        if not valuation_path.is_absolute():
            valuation_path = Path(path).parent / valuation_path
        with valuation_path.open("rb") as stream:
            valuation = tomllib.load(stream)
        if set(valuation) != {"pe", "ps"}:
            raise ValueError("统一估值配置必须且只能包含 pe、ps")
        valuation = {key: positive(value, key) for key, value in valuation.items()}
    fields = {
        "account": {"currency", "capital_hkd"},
        "fees": {"cash_subscription_hkd", "financing_subscription_hkd"},
        "financing": {"total_leverage", "annual_interest_rate", "interest_days", "max_loan_hkd"},
        "trading_fees": {"buy_rate", "sell_rate", "sell_fixed_hkd"},
    }
    for section, keys in fields.items():
        if not isinstance(raw.get(section), dict) or set(raw[section]) - keys:
            raise ValueError(f"IPO 配置 {section} 缺失或含未知字段")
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
    watch = raw.get("watch", {})
    if not isinstance(watch, dict):
        raise ValueError("watch 必须是配置表")
    if set(watch) - {"enabled", "send_time", "timezone", "markets", "codes", "proxy", "days_ahead",
                     "margin_max_age_hours", "quote_max_age_hours", "poll_seconds"}:
        raise ValueError("watch 含未知字段")
    enabled = watch.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("watch.enabled 必须是布尔值")
    clock = watch.get("send_time", "11:00")
    if not isinstance(clock, str) or not re.fullmatch(r"\d{2}:\d{2}", clock):
        raise ValueError("watch.send_time 必须是 HH:MM")
    markets = watch.get("markets", ["HK"])
    if not isinstance(markets, list) or not markets or any(not isinstance(m, str) or m not in {"HK", "US", "CN"} for m in markets) or len(set(markets)) != len(markets):
        raise ValueError("watch.markets 必须是 HK/US/CN 的不重复列表")
    codes = watch.get("codes", [])
    if not isinstance(codes, list) or any(not isinstance(c, str) or not re.fullmatch(r"\d{5}", c) for c in codes) or len(set(codes)) != len(codes):
        raise ValueError("watch.codes 必须是不重复的五位港股代码字符串列表")
    proxy = watch.get("proxy", "")
    if not isinstance(proxy, str) or (proxy and (urlsplit(proxy).scheme not in {"http", "https"} or not urlsplit(proxy).hostname)):
        raise ValueError("watch.proxy 必须是 HTTP 代理地址或空字符串")
    days = watch.get("days_ahead", 31)
    poll = watch.get("poll_seconds", 300)
    if type(days) is not int or not 1 <= days <= 90 or type(poll) is not int or not 30 <= poll <= 3600:
        raise ValueError("days_ahead 需为 1–90，poll_seconds 需为 30–3600")
    rules = raw.get("stocks", {})
    if not isinstance(rules, dict):
        raise ValueError("stocks 必须是按股票代码组织的配置表")
    rule_fields = {"methods", "pe_range", "ps_range", "pe_peers", "a_symbol", "ah_peers", "ah_discount_range",
                   "financial_year", "reallocated_shares", "allocation_note", "a_share_ratio", "b_to_a_demand_ratio",
                   "application_shares", "risk_reviewed", "note", "hkd_per_cny", "fx_as_of"}
    for code, rule in rules.items():
        if not re.fullmatch(r"\d{5}", code) or not isinstance(rule, dict) or set(rule) - rule_fields:
            raise ValueError("stocks 代码或字段无效")
        methods = rule.get("methods", [])
        if not isinstance(methods, list) or any(not isinstance(m, str) or m not in {"pe", "ps", "ah"} for m in methods) or len(set(methods)) != len(methods):
            raise ValueError(f"{code}.methods 只支持 pe/ps/ah")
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
        if "risk_reviewed" in rule and type(rule["risk_reviewed"]) is not bool:
            raise ValueError("risk_reviewed 必须是布尔值")
        for key in ("financial_year", "application_shares", "reallocated_shares"):
            if key in rule and (type(rule[key]) is not int or rule[key] < 0):
                raise ValueError(f"{key} 必须是非负整数")
        if rule.get("reallocated_shares", 0) and not rule.get("allocation_note"):
            raise ValueError("填写调拨股数时需同时填写 allocation_note 来源或情景说明")
        if "a_share_ratio" in rule:
            positive(rule["a_share_ratio"], "a_share_ratio")
            number(rule["a_share_ratio"], "a_share_ratio", 0, 1)
        if "b_to_a_demand_ratio" in rule:
            positive(rule["b_to_a_demand_ratio"], "b_to_a_demand_ratio")
        peers = rule.get("pe_peers", [])
        if not isinstance(peers, list) or any(not isinstance(x, str) or not re.fullmatch(r"HK\.\d{5}", x) for x in peers):
            raise ValueError("pe_peers 需为 HK.代码列表")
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
                       positive(watch.get("quote_max_age_hours", 120), "quote_max_age_hours"), poll, rules, valuation)
