"""Three explicit configuration files; consumers validate their own sections."""
from pathlib import Path
import tomllib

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
        if required:
            raise
        return {}
    for key in name.split(".") if name else ():
        if not isinstance(data, dict):
            raise ValueError(f"配置 [{name}] 必须是表")
        if key not in data:
            if required:
                raise ValueError(f"配置缺少 [{name}]")
            return {}
        data = data[key]
    if not isinstance(data, dict):
        raise ValueError(f"配置 [{name}] 必须是表")
    return data


def table(value, fields, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} 必须是配置表")
    unknown = set(value) - set(fields)
    if unknown:
        raise ValueError(f"{name} 含未知字段：{', '.join(sorted(unknown))}")
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise ValueError(f"{name} 必须是布尔值")
    return value


def integer(value, name, minimum=0, maximum=None):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{name} 必须是 {minimum}–{maximum if maximum is not None else '∞'} 的整数")
    return value


def string_list(value, name, *, choices=None, pattern=None, unique=False, nonempty=False):
    import re
    if (not isinstance(value, list) or (nonempty and not value)
            or any(not isinstance(v, str) or (choices is not None and v not in choices)
                   or (pattern is not None and not re.fullmatch(pattern, v)) for v in value)
            or (unique and len(set(value)) != len(value))):
        raise ValueError(f"{name} 列表含无效条目或重复值")
    return tuple(value)
