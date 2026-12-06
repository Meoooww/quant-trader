"""Binance Spot Demo Trading and live REST clients."""
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
CONFIG = ROOT / "configs/local/binance-spot.toml"
HOSTS = {"demo": "https://demo-api.binance.com", "live": "https://api.binance.com"}


def client(env, *, signed=True):
    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_spot.spot import Spot

    keys = {}
    if signed:
        if not CONFIG.is_file():
            raise ValueError(f"请先配置 {CONFIG}")
        try:
            with CONFIG.open("rb") as file:
                section = tomllib.load(file).get(env, {})
        except tomllib.TOMLDecodeError:
            raise ValueError("binance-spot.toml 格式错误") from None
        for field in ("api_key", "api_secret"):
            if not isinstance(section, dict) or not isinstance(section.get(field), str) or not section[field].strip():
                raise ValueError(f"请在 {CONFIG} 的 [{env}] 中填写 {field}")
            keys[field] = section[field].strip()
    config = ConfigurationRestAPI(base_path=HOSTS[env], timeout=10000, retries=0, **keys)
    return Spot(config_rest_api=config).rest_api


def payload(response):
    value = response.data()
    if isinstance(value, list):
        return [item.to_dict() if hasattr(item, "to_dict") else item for item in value]
    return value.to_dict() if hasattr(value, "to_dict") else value


def run_request(api, args):
    if args.action == "depth":
        from .spot import read_depth
        return read_depth(args.symbol, api)
    if args.action == "account":
        data = payload(api.get_account())
        return {"canTrade": data["canTrade"], "accountType": data["accountType"],
                "balances": [b for b in data["balances"] if b["asset"] in {"BTC", "USDT", "PAXG"}]}
    if args.action == "rules":
        data = payload(api.exchange_info(symbol=args.symbol))
        symbol, = data["symbols"]
        return {k: symbol[k] for k in ("symbol", "status", "orderTypes", "filters")}
    if args.action in ("validate", "place"):
        method = api.order_test if args.action == "validate" else api.new_order
        result = payload(method(symbol=args.symbol, side=args.side, type="LIMIT",
                                time_in_force="GTC", price=args.price, quantity=args.qty,
                                new_client_order_id=args.id))
        if args.action == "validate":
            return {"validated": True}
        if not isinstance(result, dict) or not result.get("orderId"):
            raise ValueError("下单回报缺少 orderId")
        return result
    params = {"symbol": args.symbol, "orig_client_order_id": args.id}
    if args.action == "cancel":
        return payload(api.delete_order(**params))
    order = payload(api.get_order(**params))
    if args.action == "fills":
        trades = payload(api.my_trades(symbol=args.symbol, order_id=order["orderId"]))
        return [{k: v for k, v in trade.items() if k != "additional_properties"}
                for trade in trades]
    return order
