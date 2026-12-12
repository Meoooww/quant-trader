"""Independent per-trade residual limits for the two arbitrage strategies."""
from quant_trader.settings import DEFAULT_CONFIG, section

from quant_trader.strategies.btc_basis import dec

CONFIG = DEFAULT_CONFIG


def residual_tolerance(strategy, path=None):
    key = {"basis": "residual_tolerance_usd", "cross_spot": "residual_tolerance_usdt"}[strategy]
    path = CONFIG if path is None else path
    data = section("arbitrage", path)
    value = dec(data.get(strategy, {}).get(key, "0"))
    if value < 0:
        raise ValueError(f"[{strategy}] {key} must be nonnegative")
    return value


def within_tolerance(residual, threshold):
    return residual == 0 or abs(residual) < threshold
