import unittest
from unittest.mock import Mock, patch

from quant_trader.gateways.binance.cross_spot import BinanceSpot
from quant_trader.gateways.okx.cross_spot import OKXSpot


class CrossOrderStatusTests(unittest.TestCase):
    def test_binance_cumulative_fill_without_trade_history(self):
        adapter = BinanceSpot.__new__(BinanceSpot)
        adapter.symbol, adapter.asset, adapter.api = "BTCUSDT", "BTC", Mock()
        response = dict(orderId=123, clientOrderId="cid", symbol="BTCUSDT", side="BUY",
                        status="EXPIRED", executedQty="0.01", cummulativeQuoteQty="600")
        with patch("quant_trader.gateways.binance.cross_spot.payload", return_value=response):
            row = adapter.status("buy", "cid", include_fills=False)
        self.assertTrue(row["terminal"])
        self.assertEqual(str(row["qty"]), "0.01")
        self.assertEqual(row["quote"], 600)
        self.assertEqual(row["fills"], [])
        adapter.api.my_trades.assert_not_called()

    def test_okx_cumulative_fee_without_trade_history(self):
        adapter = OKXSpot.__new__(OKXSpot)
        adapter.symbol, adapter.asset, adapter.g = "BTC-USDT", "BTC", Mock()
        adapter.g.api.return_value = [dict(ordId="123", clOrdId="cid", instId="BTC-USDT", side="buy",
            state="canceled", accFillSz="0.01", avgPx="60000", fee="-0.00001", feeCcy="BTC")]
        row = adapter.status("buy", "cid", include_fills=False)
        self.assertTrue(row["terminal"])
        self.assertEqual(row["quote"], 600)
        self.assertEqual(str(row["fee"]), "0.00001")
        self.assertEqual(row["fee_ccy"], "BTC")
        adapter.g.api.assert_called_once_with("trade/order", {"instId":"BTC-USDT", "clOrdId":"cid"})

    def test_wrong_order_identity_rejected(self):
        adapter = OKXSpot.__new__(OKXSpot)
        adapter.symbol, adapter.g = "BTC-USDT", Mock()
        adapter.g.api.return_value = [dict(clOrdId="other", instId="BTC-USDT", side="buy")]
        with self.assertRaisesRegex(ValueError, "身份"):
            adapter.status("buy", "cid", include_fills=False)
