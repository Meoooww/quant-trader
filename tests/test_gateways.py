from unittest import TestCase
from unittest.mock import Mock, patch
from quant_trader.gateways.binance.cross_spot import BinanceSpot
from quant_trader.gateways.okx.cross_spot import OKXSpot


class GatewayAcceptance(TestCase):
    def test_terminal_quantity_without_fill_history_and_wrong_identity(self):
        cases = (
            (BinanceSpot, "BTCUSDT", dict(orderId=123, clientOrderId="cid", symbol="BTCUSDT", side="BUY",
                 status="EXPIRED", executedQty="0.01", cummulativeQuoteQty="600"), "clientOrderId"),
            (OKXSpot, "BTC-USDT", dict(ordId="123", clOrdId="cid", instId="BTC-USDT", side="buy",
                 state="canceled", accFillSz="0.01", avgPx="60000", fee="-0.00001", feeCcy="BTC"), "clOrdId"))
        for cls, symbol, response, identity in cases:
            with self.subTest(venue=cls.__name__), patch(
                    "quant_trader.gateways.binance.cross_spot.payload", return_value=response):
                adapter = cls.__new__(cls)
                adapter.asset, adapter.symbol = "BTC", symbol
                adapter.api, adapter.g = Mock(), Mock()
                adapter.g.api.return_value = [response]
                adapter.fills = Mock(side_effect=AssertionError("must not wait for fill history"))
                result = adapter.status("buy", "cid", include_fills=False)
                self.assertEqual((result["terminal"], str(result["qty"]), result["quote"]), (True, "0.01", 600))
                if cls is OKXSpot:
                    self.assertEqual((str(result["fee"]), result["fee_ccy"]), ("0.00001", "BTC"))
                response[identity] = "other"
                with self.assertRaises(ValueError):
                    adapter.status("buy", "cid", include_fills=False)
