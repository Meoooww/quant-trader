"""Global channel configuration; each service explicitly owns its durable queue."""
from pathlib import Path
from urllib.parse import urlsplit

from quant_trader.validation import reject_if
from quant_trader.network import load_proxy
from quant_trader.settings import DEFAULT_CONFIG, boolean, integer, section, string_list, table, text


DEFAULT_CHANNELS = ("pushover",)
CHANNELS = ("pushover", "xiaoai")


def pushover_settings(api_config):
    channel = section("pushover", api_config)
    if channel.get("enabled", True) is not True: return None
    credentials = {}
    for field in ("token", "user", "device"):
        value = channel.get(field)
        if not isinstance(value, str) or not value.strip() or value.startswith("REPLACE"):
            raise ValueError(f"请在 api.toml 中填写 pushover.{field}")
        credentials[field] = value.strip()
    proxy = load_proxy("pushover", api_config)
    if proxy is not None:
        credentials["proxy"] = proxy
    return credentials


def load_settings(path=DEFAULT_CONFIG):
    config = section("notifications", Path(path).with_name("setting.toml"))
    if config.get("enabled", False) is not True: return None
    return pushover_settings(Path(path).with_name("api.toml"))


def home_assistant_settings(api):
    row = table(section("homeassistant", api), {"enabled", "base_url", "token", "entity_id"}, "homeassistant")
    if not boolean(row.get("enabled", False), "homeassistant.enabled"):
        return None
    url = text(row, "base_url").rstrip("/")
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.port != 0
                 and not (parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment))
    except ValueError:
        valid = False
    reject_if(not valid, "homeassistant.base_url 必须是 HA 的 HTTP(S) 基础地址")
    token = text(row, "token")
    reject_if(token.startswith("REPLACE"), "请在 api.toml 填写 homeassistant.token")
    speakers = string_list(row.get("entity_id"), "homeassistant.entity_id",
                           pattern=r"notify\.[a-z0-9_]+", unique=True, nonempty=True)
    return url, token, speakers


def load_delivery(path=DEFAULT_CONFIG):
    """Resolve message categories to individual delivery destinations."""
    config = section("notifications", Path(path).with_name("setting.toml"))
    reject_if(config.get("enabled") is not True, "请在 setting.toml 启用 notifications")
    api = Path(path).with_name("api.toml")
    routes = {"default": DEFAULT_CHANNELS}
    configured = config.get("channels", {})
    reject_if(not isinstance(configured, dict), "notifications.channels 必须是类别表")
    for category, row in configured.items():
        name = f"notifications.channels.{category}"
        table(row, CHANNELS, name)
        routes[category] = tuple(channel for channel in CHANNELS if boolean(row.get(channel), f"{name}.{channel}"))
    used = {channel for route in routes.values() for channel in route}
    credentials = pushover_settings(api) if "pushover" in used else None
    ha = home_assistant_settings(api) if "xiaoai" in used else None
    destinations = {"pushover": ("pushover",) if credentials is not None else (),
                    "xiaoai": tuple(f"xiaoai:{entity}" for entity in ha[2]) if ha else ()}
    return credentials, ha, {category: tuple(key for channel in route for key in destinations[channel])
                              for category, route in routes.items()}


def load_retention(path=DEFAULT_CONFIG):
    policies = section("notifications", Path(path).with_name("setting.toml")).get("retention_seconds", {})
    reject_if(not isinstance(policies, dict), "notifications.retention_seconds must be a category table")
    for category, seconds in policies.items():
        reject_if(not category.strip(), "通知类别不能为空")
        integer(seconds, "notifications.retention_seconds." + category)
    return {category: seconds or None for category, seconds in policies.items()}


def build_service(database, config=DEFAULT_CONFIG):
    from .channels.pushover import PushoverChannel
    from .channels.xiaoai import XiaoaiChannel
    from .service import NotificationService
    from .store import Store

    credentials, ha, routes = load_delivery(config)
    retention = load_retention(config)
    channels = {"pushover": PushoverChannel(**credentials)} if credentials is not None else {}
    if ha:
        url, token, speakers = ha
        channels.update((f"xiaoai:{entity}", XiaoaiChannel(url, token, entity)) for entity in speakers)
    return NotificationService(Store(database), channels, retention=retention, routes=routes)
