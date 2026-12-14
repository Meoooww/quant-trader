"""Global channel configuration; each service explicitly owns its durable queue."""
from pathlib import Path
from quant_trader.network import load_proxy
from quant_trader.settings import DEFAULT_CONFIG, section, integer


def load_settings(path=DEFAULT_CONFIG):
    config = section("notifications", Path(path).with_name("setting.toml"))
    if config.get("enabled", False) is not True:
        return None
    api_config = Path(path).with_name("api.toml")
    channel = section("pushover", api_config)
    if channel.get("enabled", True) is not True:
        return None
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
