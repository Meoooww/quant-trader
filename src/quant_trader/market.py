"""Exchange timestamp units, quantity grids and executable order book depth."""
from fractions import Fraction
from math import gcd, lcm

from quant_trader.validation import dec, positive

DAY_MS = 86_400_000


def common_step(a, b):
    """Smallest quantity tradable on both grids, expressed in the same asset."""
    a, b = Fraction(a), Fraction(b)
    return dec(lcm(a.numerator, b.numerator)) / gcd(a.denominator, b.denominator)


def sweep(levels, quantity, multiplier, reverse=False):
    """Return total depth, cost of available fills and last price touched."""
    levels = [(positive(p), positive(v) * multiplier) for p, v, *_ in levels]
    remaining, cost, limit = quantity, dec(0), None
    for price, size in sorted(levels, reverse=reverse):
        take = min(size, remaining)
        remaining -= take
        cost += take * price
        limit = price
        if not remaining:
            break
    return sum((v for _, v in levels), dec(0)), cost, limit
