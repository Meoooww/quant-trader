import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from requests import Response, Timeout

from quant_trader.execution.binance_commands import main


@unittest.skipUnless(find_spec("binance_sdk_spot"), "requires binance-spot extra")
class SpotAccountsTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(tmp) / "config.toml"
        path.write_text('[demo]\napi_key="demo-key"\napi_secret="demo-secret"\n'
                        '[live]\napi_key="live-key"\napi_secret="live-secret"\n')
        self.enterContext(patch("quant_trader.gateways.binance.account.CONFIG", path))
        self.enterContext(patch("quant_trader.execution.binance_commands.ROOT", Path(tmp)))
        self.send = self.enterContext(patch("requests.Session.send"))
        self.fields = "BTCUSDT --id sample --price 50000.01 --qty 0.00020000 --side BUY"

    def invoke(self, command, body):
        response = Response()
        response.status_code = 200
        response._content = json.dumps(body).encode()
        self.send.return_value = response
        with redirect_stdout(StringIO()) as out:
            main(command.split())
        return json.loads(out.getvalue())["result"]

    def test_environment_and_order_validation(self):
        for env, host in (("live", "api.binance.com"), ("demo", "demo-api.binance.com")):
            self.assertEqual(self.invoke(f"--env {env} validate " + self.fields, {}), {"validated": True})
            req = self.send.call_args.args[0]
            url = urlsplit(req.url)
            self.assertEqual((req.method, url.hostname, url.path), ("POST", host, "/api/v3/order/test"))
            self.assertEqual(req.headers["X-MBX-APIKEY"], env + "-key")
            query = parse_qs(url.query)
            self.assertIn("signature", query)
            self.assertEqual(query["quantity"], ["0.00020000"])
            self.assertEqual(query["type"], ["LIMIT"])

    def test_live_write_guard(self):
        for cmd in ("place " + self.fields, "cancel BTCUSDT --id sample"):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main(("--env live " + cmd).split())
        self.send.assert_not_called()

    def test_timeout_after_submission_blocks_repeated_order(self):
        self.send.side_effect = Timeout("signed request")
        for _ in range(2):
            with redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
                main(("--env demo place " + self.fields).split())
            self.assertNotIn("signed request", err.getvalue())
        self.send.assert_called_once()
        self.assertEqual(urlsplit(self.send.call_args.args[0].url).path, "/api/v3/order")

    def test_account_status_fills_and_cancel(self):
        account = {"canTrade": True, "accountType": "SPOT", "balances": [
            {"asset": "USDT", "free": "10", "locked": "1"}]}
        self.assertEqual(self.invoke("--env demo account", account), account)
        order = {"orderId": 17, "status": "PARTIALLY_FILLED", "executedQty": "0.0001"}
        self.assertEqual(self.invoke("--env demo place " + self.fields, order)["orderId"], 17)
        self.assertEqual(self.invoke("--env demo status BTCUSDT --id sample", order), order)
        responses = []
        fills = [{"orderId": 17, "commissionAsset": "BTC", "commission": "0.000001"}]
        for data in (order, fills):
            res = Response()
            res.status_code = 200
            res._content = json.dumps(data).encode()
            responses.append(res)
        self.send.side_effect = responses
        self.assertEqual(self.invoke("--env demo fills BTCUSDT --id sample", {}), fills)
        self.assertEqual(parse_qs(urlsplit(self.send.call_args.args[0].url).query)["orderId"], ["17"])
        self.send.side_effect = None
        self.invoke("--env demo cancel BTCUSDT --id sample", {"orderId": 17, "status": "CANCELED"})
        self.assertEqual(self.send.call_args.args[0].method, "DELETE")
