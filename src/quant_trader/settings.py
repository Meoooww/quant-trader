"""Explicit configuration files; consumers validate their own sections."""
from pathlib import Path
import tomllib, re
from dataclasses import dataclass
from datetime import time
from zoneinfo import ZoneInfo

from quant_trader.validation import reject_if
from quant_trader.runtime_paths import ROOT

CONFIG_DIR = ROOT / "configs/local"
DEFAULT_CONFIG = CONFIG_DIR / "setting.toml"
DIGEST_CONFIG = CONFIG_DIR / "daily-digest.toml"
IPO_CONFIG = CONFIG_DIR / "ipo.toml"
API_CONFIG = CONFIG_DIR / "api.toml"


def section(name, path=DEFAULT_CONFIG, *, required=False):
    path = Path(path)
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except FileNotFoundError:
        if required: raise
        return {}
    for key in name.split(".") if name else ():
        reject_if(not isinstance(data, dict), f"配置 [{name}] 必须是表")
        if key not in data:
            reject_if(required, f"配置缺少 [{name}]")
            return {}
        data = data[key]
    reject_if(not isinstance(data, dict), f"配置 [{name}] 必须是表")
    return data


def table(value, fields, name):
    reject_if(not isinstance(value, dict), f"{name} 必须是配置表")
    unknown = set(value) - set(fields)
    if unknown: raise ValueError(f"{name} 含未知字段：{', '.join(sorted(unknown))}")
    return value


def boolean(value, name):
    reject_if(type(value) is not bool, f"{name} 必须是布尔值")
    return value


def integer(value, name, minimum=0, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{name} 必须是 {minimum}–{maximum if maximum is not None else '∞'} 的整数")
    return value


def string_list(value, name, *, choices=None, pattern=None, unique=False, nonempty=False):
    if (not isinstance(value, list) or (nonempty and not value)
            or any(not isinstance(v, str) or (choices is not None and v not in choices)
                   or (pattern is not None and not re.fullmatch(pattern, v)) for v in value)
            or (unique and len(set(value)) != len(value))):
        raise ValueError(f"{name} 列表含无效条目或重复值")
    return tuple(value)


def text(row, key, default=None):
    value = row.get(key, default)
    reject_if(not isinstance(value, str) or any(ord(c) < 32 for c in value), f"{key} 必须是单行文字")
    reject_if(default is None and not value.strip(), f"{key} 不能为空")
    return value.strip()


@dataclass(frozen=True)
class Schedule:
    enabled: bool
    send_time: time
    timezone: ZoneInfo


def schedule(row, *, required=False):
    clock = text(row, "send_time") if required else row.get("send_time", "11:00")
    zone = text(row, "timezone", None if required else "Asia/Shanghai")
    reject_if(not isinstance(clock, str) or not re.fullmatch(r"\d{2}:\d{2}", clock), "send_time 必须使用 HH:MM 格式")
    return time.fromisoformat(clock), ZoneInfo(zone)
