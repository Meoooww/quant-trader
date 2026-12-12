from support import Case
from decimal import Decimal
import json

from quant_trader.monitoring import cross_performance as perf
from quant_trader.runtime_paths import RuntimePaths


class CrossPerformanceTest(Case):
    def setUp(self):
        super().setUp()
        self.paths = RuntimePaths(self.root/"var")
        self.config = self.root/"setting.toml"
        self.config.write_text('[capital.cross_btc]\nquote="200"\nbase="1"\n')
        self.directory = self.paths.cross_journal("demo")
        self.directory.mkdir(parents=True)
        self.record = dict(asset="BTC",mode="open",state="attention",attempted=["buy","sell"],
            books={"binance":{"received_at":"2026-12-01T00:00:00+00:00","bids":[["99","1"]],"asks":[["101","1"]]}},
            plan={"rebalance":"100"}, orders={
                "buy":{"terminal":True,"qty":"1","fills":[["a","1","100","BTC","0.01"]]},
                "sell":{"terminal":True,"qty":"0","fills":[]}})
        self.write()

    def write(self):
        (self.directory/"trade.json").write_text(json.dumps(self.record))

    def sample(self, price="110", at=1800000000000):
        perf.sample("BTC", Decimal(price), at, paths=self.paths, config=self.config)
        return perf.read("BTC", self.paths)

    def test_changed_allocation_does_not_reset_old_history(self):
        self.sample()
        self.config.write_text('[capital.cross_btc]\nquote="300"\nbase="1"\n')
        with self.assertRaisesRegex(ValueError,"登记资金流"):
            self.sample(at=1800000060000)
        self.assertEqual(perf.read("BTC",self.paths)["budget"],"300")

    def test_recovery_fills_count_once_in_performance(self):
        self.record["plan"].update(buy="binance",sell="okx")
        self.record["recoveries"] = [dict(side="sell",client_order_id="recovery",order={
            "order":"new", "terminal":True,"qty":"0.99",
            "fills":[["rf","0.99","108.9","USDT","0.1089"]]})]
        self.record["state"]="paired"
        self.write()
        result=self.sample()
        self.assertEqual(Decimal(result["pnl"]),Decimal("8.7911"))
        self.assertFalse(result["pending"])
        self.assertEqual(self.sample()["pnl"],result["pnl"])

    def test_duplicate_fills_and_unvalued_fees_are_rejected_even_if_fees_offset(self):
        for fills in ([['same','0.5','50','BTC','0']] * 2,
                      [['one','0.5','50','BNB','1'], ['two','0.5','50','BNB','-1']]):
            with self.subTest(fills=fills):
                self.record["orders"]["buy"]["fills"] = fills
                self.write()
                with self.assertRaises(ValueError):
                    self.sample()
