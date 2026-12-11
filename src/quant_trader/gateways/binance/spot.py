"""Read a five-level spot order book from Binance's public market data host."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation


def _prices(levels):
    if not levels:
        raise ValueError("盘口缺少买盘或卖盘")
    prices = []
    for price, quantity in levels:
        try:
            price_value, qty_value = Decimal(price), Decimal(quantity)
        except InvalidOperation as exc:
            raise ValueError("盘口价格或数量格式无效") from exc
        if not all(v.is_finite() and v > 0 for v in (price_value, qty_value)):
            raise ValueError("盘口价格和数量必须为有限正数")
        prices.append(price_value)
    return prices


def read_depth(symbol, api=None):
    try:
        from binance_common.configuration import ConfigurationRestAPI
        from binance_common.errors import Error
        from binance_sdk_spot.rest_api.models.depth_response import DepthResponse
        from binance_sdk_spot.rest_api.models.enums import DepthSymbolStatusEnum
        from binance_sdk_spot.spot import Spot
    except ModuleNotFoundError as exc:
        raise RuntimeError(f"缺少依赖 {exc.name}，请按 README-Biance.md 安装币安 SDK") from exc

    if api is None:
        config = ConfigurationRestAPI(base_path="https://data-api.binance.vision",
                                      timeout=5000, retries=0)
        api = Spot(config_rest_api=config).rest_api
    try:
        response = api.depth(
            symbol=symbol, limit=5, symbol_status=DepthSymbolStatusEnum.TRADING)
        received_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        book = response.data()
    except Error as exc:
        raise RuntimeError(str(exc)) from exc

    if not isinstance(book, DepthResponse):
        raise ValueError("币安返回的盘口格式无效")
    bids, asks = _prices(book.bids), _prices(book.asks)
    if (any(a <= b for a, b in zip(bids, bids[1:]))
            or any(a >= b for a, b in zip(asks, asks[1:]))
            or bids[0] >= asks[0]):
        raise ValueError("盘口价格交叉或档位顺序无效")
    if book.last_update_id is None:
        raise ValueError("盘口缺少 lastUpdateId")
    return {"venue": "binance", "symbol": symbol, "received_at": received_at,
            "last_update_id": book.last_update_id, "bids": book.bids, "asks": book.asks}
