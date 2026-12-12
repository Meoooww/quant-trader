import json
from support import Case
from unittest.mock import Mock

from quant_trader.execution.basis_accounting import cross_spot_changes
from basis_fixture import START
from quant_trader.runtime_paths import RuntimePaths
from quant_trader.strategies.btc_basis import dec


class SharedAccountTests(Case):
    def setUp(self):
        super().setUp()
        self.paths = RuntimePaths(self.root)
        self.patched('quant_trader.execution.basis_accounting.PATHS', new=self.paths)
        directory = self.paths.cross_journal('demo')
        directory.mkdir(parents=True)
        self.record = dict(asset='BTC', accounts={'okx':'42'}, plan={'sell':'okx'},
                           attempted=['sell'], orders={'sell':{'order':'original'}},
                           recoveries=[{'side':'sell','order':{'order':'recovery'}}])
        self.path = directory/'trade.json'
        self.path.write_text(json.dumps(self.record))
        self.g = Mock()

    def bill(self, **updates):
        row = dict(billId='1', ordId='recovery', ccy='BTC', instType='SPOT',
                   instId='BTC-USDT', type='2', ts=str(START+1), balChg='-0.00011988')
        return dict(row, **updates)

    def test_only_known_same_account_bills_in_window_are_counted_once(self):
        valid = self.bill()
        self.g.api.return_value = [valid, valid, self.bill(billId='2',ordId='original',balChg='0.00001'),
            self.bill(billId='3',ordId='unrelated'), self.bill(billId='4',ccy='USDT'),
            self.bill(billId='5',ts=str(START)), self.bill(billId='6',ts=str(START+11)),
            self.bill(billId='7',type='1'), self.bill(billId='8',instId='BTC-USDC')]
        change, bills = cross_spot_changes(self.g, '42', START, START+10)
        self.assertEqual(change, dec('-0.00010988'))
        self.assertEqual(len(bills), 2)
        self.assertEqual(bills[0]["strategy"], "cross-spot")
        self.assertEqual(bills[0]["trade"], "trade")
        self.assertEqual(bills[0]["source"], "recovery")
        self.assertEqual(bills[1]["source"], "original")
        self.assertEqual(cross_spot_changes(self.g, '43', START, START+10), (0, []))
        self.assertEqual(self.g.api.call_count, 1)

    def test_duplicate_ownership_and_conflicting_bills_are_rejected(self):
        duplicate = self.path.with_name('other-trade.json')
        duplicate.write_text(json.dumps(self.record))
        with self.assertRaisesRegex(ValueError, '重复归属'):
            cross_spot_changes(self.g, '42', START, START+10)
        self.g.api.assert_not_called()
        duplicate.unlink()
        self.g.api.return_value = [self.bill(), self.bill(balChg='0.01')]
        with self.assertRaisesRegex(ValueError, '账单内容冲突'):
            cross_spot_changes(self.g, '42', START, START+10)
