from dataclasses import dataclass
from pathlib import Path
import tomllib


ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = ROOT / "configs/local/notifications.toml"


@dataclass(frozen=True)
class Settings:
    database: Path
    account: str
    ttl: int
    pushover: dict


def load_settings(path=DEFAULT_CONFIG):
    path = Path(path)
    if not path.exists():
        return None
    with path.open("rb") as source:
        config = tomllib.load(source)
    if config.get("enabled", False) is not True:
        return None
    if config.get("environment") != "SIMULATE" or config.get("gateway") != "FUTU_PAPER":
        raise ValueError("Only FUTU_PAPER / SIMULATE notifications are supported")
    account = config.get("account", "")
    if not isinstance(account, str) or not account.strip() or account.startswith("REPLACE"):
        raise ValueError("Set a stable account alias before enabling notifications")
    ttl = config.get("ttl_seconds", 300)
    if type(ttl) is not int or not 30 <= ttl <= 3600:
        raise ValueError("ttl_seconds must be between 30 and 3600")
    section = config.get("pushover", {})
    if section.get("enabled", True) is not True:
        return None
    credentials = {}
    for field in ("token", "user", "device"):
        value = section.get(field)
        if not isinstance(value, str) or not value.strip() or value.startswith("REPLACE"):
            raise ValueError(f"请在通知配置中填写 pushover.{field}")
        credentials[field] = value.strip()
    database = ROOT / "var/notifications" / account.encode().hex() / "SIMULATE.sqlite3"
    return Settings(database, account, ttl, credentials)


def build_service(settings):
    from .channels.pushover import PushoverChannel
    from .service import NotificationService
    from .store import Store

    return NotificationService(Store(settings.database), {"pushover": PushoverChannel(**settings.pushover)})
