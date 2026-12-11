import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from quant_trader.execution.basis_accounting import cross_spot_changes
from quant_trader.execution.basis_ledger import Ledger
from quant_trader.execution.basis_replay import sample, START
from quant_trader.execution.basis_watch import risk_alarm
from quant_trader.runtime_paths import RuntimePaths
from quant_trader.strategies.btc_basis import dec


class SharedAccountTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = RuntimePaths(Path(tmp.name))
        mock = patch('quant_trader.execution.basis_accounting.PATHS', self.paths)
        mock.start()
        self.addCleanup(mock.stop)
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

    def test_pagination_and_no_forward_progress(self):
        first = [self.bill(billId=str(i),ordId='unrelated') for i in range(100)]
        self.g.api.side_effect = [first, [self.bill(billId='100')]]
        change, _ = cross_spot_changes(self.g, '42', START, START+10)
        self.assertEqual(change, dec('-0.00011988'))
        self.assertEqual(self.g.api.call_args.args[1]['after'], '99')
        self.g.api.side_effect = [first, first]
        with self.assertRaisesRegex(ValueError, '分页未前进'):
            cross_spot_changes(self.g, '42', START, START+10)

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

    def test_other_accounts_and_paper_records_do_not_claim_bills(self):
        paper = self.paths.cross_journal('paper')
        paper.mkdir(parents=True)
        (paper/'paper.json').write_text(json.dumps(self.record))
        self.record['accounts']['okx'] = '43'
        self.path.write_text(json.dumps(self.record))
        self.assertEqual(cross_spot_changes(self.g, '42', START, START+10), (0, []))
        self.g.api.assert_not_called()


class RiskClockTests(unittest.TestCase):
    def test_restart_clock_after_each_accepted_state(self):
        for field in ('verified_pair', 'fee_tail', 'residual_accepted'):
            with self.subTest(field=field), TemporaryDirectory() as tmp:
                ledger = Ledger(Path(tmp)/'basis.sqlite3')
                plan, spot, future = sample()
                ledger.decide('trade', 'OKX_DEMO/42', plan, spot, future, START)
                ledger.record('trade', 'safe', 'reconcile', START+1000, matches=True,
                              spot_btc='0.1',short_btc='0.1',pending=[], **{field:True})
                service = Mock()
                service.store.rows.return_value = []
                risk_alarm(ledger,'42',service,START+100000)
                service.publish.assert_not_called()
                ledger.record('trade','bad','reconcile',START+100000, matches=False,
                              spot_btc='0',short_btc='0.1',pending=[],verified_pair=False)
                risk_alarm(ledger,'42',service,START+114999)
                service.publish.assert_not_called()
                risk_alarm(ledger,'42',service,START+115000)
                self.assertIn('已有 15 秒',service.publish.call_args.args[0].body)
