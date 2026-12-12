"""Binance Spot Demo Trading and live REST clients."""
import tomllib
from quant_trader.settings import API_CONFIG, section as config_section

CONFIG = API_CONFIG
HOSTS = {"demo": "https://demo-api.binance.com", "live": "https://api.binance.com"}


def client(env, *, signed=True):
    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_spot.spot import Spot

    keys = {}
    if signed:
        if not CONFIG.is_file():
            raise ValueError(f"请先配置 {CONFIG}")
        try:
            section = config_section("binance." + env, CONFIG)
        except tomllib.TOMLDecodeError:
            raise ValueError("api.toml 格式错误") from None
        for field in ("api_key", "api_secret"):
            if not isinstance(section, dict) or not isinstance(section.get(field), str) or not section[field].strip():
                raise ValueError(f"请在 {CONFIG} 的 [binance.{env}] 中填写 {field}")
            keys[field] = section[field].strip()
    config = ConfigurationRestAPI(base_path=HOSTS[env], timeout=10000, retries=0, **keys)
    return Spot(config_rest_api=config).rest_api


def payload(response):
    value = response.data()
    if isinstance(value, list):
        return [item.to_dict() if hasattr(item, "to_dict") else item for item in value]
    return value.to_dict() if hasattr(value, "to_dict") else value
