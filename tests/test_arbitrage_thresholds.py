from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from quant_trader.execution.arbitrage_thresholds import residual_tolerance


class ArbitrageThresholdTests(unittest.TestCase):
    def test_independent_values_missing_zero_and_invalid(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"thresholds.toml"
            self.assertEqual(residual_tolerance("basis", path), 0)
            path.write_text('[basis]\nresidual_tolerance_usd="0.01"\n'
                            '[cross_spot]\nresidual_tolerance_usdt="0.02"\n')
            self.assertEqual(residual_tolerance("basis", path), Decimal("0.01"))
            self.assertEqual(residual_tolerance("cross_spot", path), Decimal("0.02"))
            for value in ("-1", "NaN", "Infinity", "invalid"):
                path.write_text(f'[cross_spot]\nresidual_tolerance_usdt="{value}"\n')
                with self.assertRaises(ValueError):
                    residual_tolerance("cross_spot", path)
