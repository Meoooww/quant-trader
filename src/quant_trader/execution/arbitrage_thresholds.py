"""Independent per-trade residual limits for the two arbitrage strategies."""
import tomllib

from quant_trader.runtime_paths import ROOT
from quant_trader.strategies.btc_basis import dec

CONFIG = ROOT / "configs/local/arbitrage.toml"


def residual_tolerance(strategy, path=None):
    key = {"basis": "residual_tolerance_usd", "cross_spot": "residual_tolerance_usdt"}[strategy]
    path = CONFIG if path is None else path
    data = tomllib.loads(path.read_text()) if path.exists() else {}
    value = dec(data.get(strategy, {}).get(key, "0"))
    if value < 0:
        raise ValueError(f"[{strategy}] {key} must be nonnegative")
    return value


def within_tolerance(residual, threshold):
    return residual == 0 or abs(residual) < threshold
