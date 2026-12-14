"""Binance Spot Demo Trading and live REST clients."""
import tomllib
from quant_trader.settings import API_CONFIG, section as config_section
from quant_trader.network import configure_proxy, load_proxy

CONFIG = API_CONFIG
HOSTS = {"demo": "https://demo-api.binance.com", "live": "https://api.binance.com"}


def rest_client(base_path, network, *, timeout=10000, **keys):
    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_spot.spot import Spot

    config = ConfigurationRestAPI(base_path=base_path, timeout=timeout, retries=0, **keys)
    api = Spot(config_rest_api=config).rest_api
    # The installed SDK shares this session with all endpoint groups.
    configure_proxy(api._session, load_proxy(network, CONFIG))
    return api


def client(env, *, signed=True):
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
    return rest_client(HOSTS[env], "binance." + env, **keys)


def payload(response):
    value = response.data()
    if isinstance(value, list):
        return [item.to_dict() if hasattr(item, "to_dict") else item for item in value]
    return value.to_dict() if hasattr(value, "to_dict") else value
