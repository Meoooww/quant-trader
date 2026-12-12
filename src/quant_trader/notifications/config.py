"""Global channel configuration; each service explicitly owns its durable queue."""
from pathlib import Path
from urllib.parse import urlsplit
from quant_trader.settings import DEFAULT_CONFIG, section, integer


def load_settings(path=DEFAULT_CONFIG):
    config = section("notifications", Path(path).with_name("setting.toml"))
    if config.get("enabled", False) is not True:
        return None
    channel = section("pushover", Path(path).with_name("api.toml"))
    if channel.get("enabled", True) is not True:
        return None
    credentials = {}
    for field in ("token", "user", "device"):
        value = channel.get(field)
        if not isinstance(value, str) or not value.strip() or value.startswith("REPLACE"):
            raise ValueError(f"请在 api.toml 中填写 pushover.{field}")
        credentials[field] = value.strip()
    if "proxy" in channel:
        proxy = channel["proxy"]
        if not isinstance(proxy, str) or (proxy and (urlsplit(proxy).scheme not in {"http", "https"} or not urlsplit(proxy).hostname)):
            raise ValueError("api.toml pushover.proxy 必须是 HTTP 代理地址或空字符串")
        credentials["proxy"] = proxy
    return credentials


def load_retention(path=DEFAULT_CONFIG):
    policies = section("notifications", Path(path).with_name("setting.toml")).get("retention_seconds", {})
    if not isinstance(policies, dict):
        raise ValueError("notifications.retention_seconds must be a category table")
    for category, seconds in policies.items():
        if not category.strip():
            raise ValueError("通知类别不能为空")
        integer(seconds, "notifications.retention_seconds." + category)
    return {category: seconds or None for category, seconds in policies.items()}


def build_service(database, config=DEFAULT_CONFIG):
    from .channels.pushover import PushoverChannel
    from .service import NotificationService
    from .store import Store

    credentials = load_settings(config)
    if credentials is None:
        raise ValueError("请在 setting.toml 启用 notifications，并在 api.toml 配置 pushover")
    return NotificationService(Store(database), {"pushover": PushoverChannel(**credentials)},
                               retention=load_retention(config))
