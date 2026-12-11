import json
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from requests import Response

from quant_trader.gateways.binance.spot import read_depth


@unittest.skipUnless(find_spec("binance_sdk_spot"), "requires binance-spot extra")
class BinanceDepthTest(unittest.TestCase):
    def read(self, bids, asks):
        response = Response()
        response.status_code = 200
        response._content = json.dumps({
            "lastUpdateId": 12, "bids": bids, "asks": asks,
        }).encode()
        with patch("requests.Session.send", return_value=response) as send:
            result = read_depth("PAXGUSDT")
        request = send.call_args.args[0]
        self.assertEqual(request.method, "GET")
        self.assertTrue(request.url.startswith("https://data-api.binance.vision/api/v3/depth?"))
        self.assertIn("symbol=PAXGUSDT", request.url)
        return result

    def test_preserves_precise_depth(self):
        bids = [["3636.61000000", "0.00000001"], ["3636.60", "1"]]
        snapshot = self.read(bids, [["3636.62", "4"]])
        self.assertEqual(snapshot["bids"], bids)
        self.assertEqual(snapshot["last_update_id"], 12)

    def test_rejects_unusable_depth(self):
        for bids in ([], [["101", "1"]], [["99", "NaN"]], [["99", "1"], ["100", "2"]]):
            with self.subTest(bids=bids), self.assertRaises(ValueError):
                self.read(bids, [["100", "1"]])
