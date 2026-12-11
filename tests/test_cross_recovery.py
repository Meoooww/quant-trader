import copy
import json
from argparse import Namespace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from quant_trader.execution import cross_spot as spot, cross_orders
from quant_trader.execution.cross_recovery import recover
from quant_trader.gateways.okx.basis_demo import DemoError


def order(oid, qty, quote, *, ccy='USDT', fee='0', terminal=True, fills=True):
    return dict(order=oid, qty=qty, quote=quote, terminal=terminal, fee=fee, fee_ccy=ccy,
                fills=[(str(oid)+'fill',qty,quote,ccy,fee)] if fills and D(qty) else [])


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/('a'*24+'.json')
        self.r = dict(id='a'*24, mode='open', source='watch', asset='BTC',
            accounts={'binance':'b','okx':'o'}, attempted=['buy','sell'],
            plan=dict(buy='binance',sell='okx',qty='1',buy_limit='10',sell_limit='11',rebalance='0'),
            rates={v:{'buy':'0.001','sell':'0.001'} for v in spot.VENUES},
            residual_tolerance_usdt='0.02',state='attention',
            orders={'buy':order('buy','1','10',ccy='BTC',fee='0.001'),
                    'sell':order('old','0','0')})
        self.v = {v:Mock() for v in spot.VENUES}
        for name, v in self.v.items():
            v.account_id.return_value=self.r['accounts'][name]
            v.prepare.return_value=dict(account=self.r['accounts'][name], balance={'BTC':D('5')},
                minimum=D('0.001'),step=D('0.001'),min_value=D('0'),tick=D('0.001'),
                fees={'buy':D('0.001'),'sell':D('0.001')})
        self.v['okx'].book.return_value={'bids':[['11','10']]}
        self.v['okx'].place.return_value='new'
        self.v['okx'].status.return_value=order('new','0.999','10.989',fee='0.010989')
        spot.write(self.path,self.r)

    def run_recovery(self, **kw):
        return recover(self.r,self.v,self.path,D('1'),**kw)

    def disk(self):return json.loads(self.path.read_text())

    def test_canceled_sell_preserved_recovery_counts_net_fees_once(self):
        old=copy.deepcopy(self.r['orders'])
        self.run_recovery()
        self.assertEqual(self.r['state'],'paired')
        self.assertEqual(self.r['inventory_change'],0)
        self.assertEqual(self.r['net_usdt_at_buy_price'],D('0.978011'))
        self.assertEqual(self.r['orders'],old)
        self.v['okx'].place.assert_called_once_with('sell','0.999','10.989','a'*24+'r1')
        original=self.r['net_usdt_at_buy_price']
        self.run_recovery()
        self.assertEqual(self.r['net_usdt_at_buy_price'],original)
        self.assertEqual(self.v['okx'].place.call_count,1)

    def test_intent_is_durable_before_send_and_timeout_never_resubmits(self):
        def timeout(*args):
            r=self.disk()
            self.assertEqual(r['recoveries'][0]['client_order_id'],args[-1])
            self.assertNotIn('order',r['recoveries'][0])
            raise TimeoutError('signed-url-must-not-be-stored')
        self.v['okx'].place.side_effect=timeout
        self.run_recovery()
        self.assertEqual(self.r['state'],'attention')
        self.assertNotIn('signed-url',self.path.read_text())
        self.r=self.disk()  # process restart after exchange accepted the order
        self.v['okx'].prepare.side_effect=RuntimeError('irrelevant fee endpoint is down')
        self.run_recovery()
        self.assertEqual(self.r['state'],'paired')
        self.assertEqual(self.v['okx'].place.call_count,1)
        self.v['okx'].status.assert_called_once_with('sell','a'*24+'r1',include_fills=False)

    def test_unknown_old_order_not_found_never_treated_as_zero_fill(self):
        del self.r['orders']['sell']
        self.v['okx'].status.side_effect=DemoError('51603','Order does not exist')
        self.run_recovery()
        self.assertEqual(self.r['state'],'attention')
        self.assertIn('51603',self.r['recovery_block'])
        self.v['okx'].place.assert_not_called()

    def test_terminal_old_order_never_queried_again(self):
        self.r['orders']['sell']=order('old','0.999','10.989',fee='0.010989')
        for v in self.v.values():v.status.side_effect=DemoError('51603','expired')
        self.run_recovery()
        self.assertEqual(self.r['state'],'paired')
        for v in self.v.values():v.status.assert_not_called();v.prepare.assert_not_called()

    def test_partial_old_sell_recovers_only_remaining(self):
        self.r['orders']['sell']=order('old','0.4','4.4',fee='0.0044')
        self.v['okx'].status.return_value=order('new','0.599','6.589',fee='0.006589')
        self.run_recovery()
        self.assertEqual(self.r['inventory_change'],0)
        self.assertEqual(self.r['net_usdt_at_buy_price'],D('0.978011'))
        self.assertEqual(self.v['okx'].place.call_args.args[1],'0.599')

    def test_partial_buy_recovers_actual_net_quantity(self):
        self.r['orders']['buy']=order('buy','0.5','5',ccy='BTC',fee='0.0005')
        self.v['okx'].prepare.return_value['step']=D('0.0001')
        self.v['okx'].status.return_value=order('new','0.4995','5.4945',fee='0.0054945')
        self.run_recovery()
        self.assertEqual(self.r['inventory_change'],0)
        self.assertEqual(self.v['okx'].place.call_args.args[1],'0.4995')

    def test_live_partial_order_prevents_any_new_order(self):
        self.r['orders']['sell']=order('old','0.4','4.4',terminal=False)
        self.v['okx'].status.return_value=self.r['orders']['sell']
        self.run_recovery()
        self.assertEqual(self.r['attention_reason'],'order_pending')
        self.v['okx'].place.assert_not_called()

    def test_partial_recovery_then_next_attempt_uses_new_id_and_remaining(self):
        self.v['okx'].status.return_value=order('new','0.4','4.4',fee='0.0044')
        self.run_recovery()
        self.assertEqual(self.r['state'],'attention')
        self.v['okx'].place.return_value='new2'
        self.v['okx'].status.return_value=order('new2','0.599','6.589',fee='0.006589')
        self.run_recovery()
        self.assertEqual(self.r['state'],'paired')
        self.assertEqual(self.r['inventory_change'],0)
        self.assertEqual(self.v['okx'].place.call_args.args[1],'0.599')
        self.assertEqual(self.v['okx'].place.call_args.args[-1],'a'*24+'r2')
        self.assertEqual(len(list(cross_orders.entries(self.r))),4)

    def test_round_down_leaves_declared_dust_without_oversell(self):
        self.v['okx'].prepare.return_value['step']=D('0.01')
        self.v['okx'].status.return_value=order('new','0.99','10.89',fee='0.01089')
        self.run_recovery()
        self.assertEqual(self.v['okx'].place.call_args.args[1],'0.99')
        self.assertEqual(self.r['inventory_change'],D('0.009'))
        self.assertEqual(self.r['state'],'attention')
        self.run_recovery()
        self.assertEqual(self.r['attention_reason'],'recovery_minimum')
        self.assertEqual(self.v['okx'].place.call_count,1)

    def test_minimum_inventory_loss_depth_and_stale_are_explicit(self):
        cases=[('recovery_minimum',lambda:self.v['okx'].prepare.return_value.update(minimum=D('2'))),
               ('recovery_inventory',lambda:self.v['okx'].prepare.return_value.update(balance={'BTC':D('0')})),
               ('recovery_loss_limit',lambda:self.v['okx'].book.return_value.update(bids=[['1','10']])),
               ('recovery_depth',lambda:self.v['okx'].book.return_value.update(bids=[['11','0.01']])),
               ('recovery_stale_book',lambda:self.v['okx'].book.return_value.update(ts='1'))]
        for reason, change in cases:
            with self.subTest(reason=reason):
                self.setUp();change();self.run_recovery()
                self.assertEqual(self.r['attention_reason'],reason)
                self.v['okx'].place.assert_not_called()

    def test_no_inventory_or_account_mismatch_never_submits(self):
        self.v['okx'].prepare.return_value['account']='wrong'
        self.run_recovery()
        self.assertEqual(self.r['attention_reason'],'account_mismatch')
        self.v['okx'].place.assert_not_called()

    def test_auto_attempt_limit_can_be_overridden_by_explicit_one_step(self):
        self.r['recoveries']=[dict(side='sell',client_order_id='earlier',order=order('earlier','0','0'))]
        with patch('quant_trader.execution.cross_recovery.policy',return_value=(D('1'),1)):
            self.run_recovery(automatic=True)
            self.assertEqual(self.r['attention_reason'],'recovery_attempt_limit')
            self.v['okx'].place.assert_not_called()
            self.run_recovery(automatic=False)
            self.assertEqual(self.r['state'],'paired')

    def test_delayed_fill_details_do_not_delay_pairing(self):
        self.v['okx'].status.return_value=order('new','0.999','10.989',fee='0.010989',fills=False)
        self.run_recovery()
        self.assertEqual(self.r['state'],'paired')
        self.assertTrue(self.r['accounting_pending'])
        self.assertTrue(self.r['pnl_estimated'])
        self.run_recovery()
        self.assertEqual(self.v['okx'].place.call_count,1)

    def test_duplicate_exchange_order_is_rejected(self):
        self.r['recoveries']=[dict(side='sell',client_order_id='earlier',order=copy.deepcopy(self.r['orders']['sell']))]
        with self.assertRaisesRegex(ValueError,'重复'):
            spot.settle(self.r)

    def test_sync_terminal_record_works_without_fee_or_account_endpoints(self):
        with patch.object(spot,'DIRECTORY',self.path.parent),patch.object(spot,'adapters',return_value=self.v):
            result=spot.dispatch(Namespace(action='sync',id=self.r['id']))
        self.assertEqual(result['inventory_change'],D('0.999'))
        for v in self.v.values():v.prepare.assert_not_called();v.account_id.assert_not_called()

    def test_wrong_recovery_order_id_is_not_booked(self):
        self.v['okx'].status.return_value['order']='wrong'
        self.run_recovery()
        self.assertEqual(self.r['state'],'attention')
        self.assertNotIn('order',self.r['recoveries'][0])
        self.assertEqual(self.v['okx'].place.call_count,1)

    def test_small_remaining_spot_bypasses_recovery_limits_and_minimums(self):
        self.r['orders']['buy']=order('buy','0.001','0.01')
        self.r['recoveries']=[dict(side='sell',client_order_id='earlier',order=order('earlier','0','0'))]
        self.r['residual_tolerance_usdt']='0.011'
        # Even an exhausted retry budget or unavailable venue must not force a
        # new sale when the confirmed remaining spot is already acceptable.
        for v in self.v.values():
            v.prepare.side_effect=RuntimeError('offline')
        with patch('quant_trader.execution.cross_recovery.policy',return_value=(D('0'),1)):
            recover(self.r,self.v,self.path,D('0'),automatic=True)
        self.assertEqual(self.r['state'],'paired')
        self.assertTrue(self.r['retained_spot'])
        self.assertEqual(self.r['inventory_change'],D('0.001'))
        self.v['okx'].place.assert_not_called()

    def test_accepted_spot_is_independent_for_each_trade(self):
        template=copy.deepcopy(self.r)
        total=D('0')
        for _ in range(3):
            self.r=copy.deepcopy(template)
            self.r['orders']['buy']=order('buy','0.001','0.01')
            self.r['residual_tolerance_usdt']='0.011'
            self.run_recovery()
            self.assertEqual(self.r['state'],'paired')
            total+=self.r['residual_usdt']
        self.assertGreater(total,D('0.011'))
        self.v['okx'].place.assert_not_called()

    def test_automatic_recovery_reads_loss_policy_after_reconciling(self):
        self.v['okx'].book.return_value={'bids':[['9','10']]}
        with patch('quant_trader.execution.cross_recovery.policy',return_value=(D('0.10'),3)):
            recover(self.r,self.v,self.path,None,automatic=True)
        self.assertEqual(self.r['attention_reason'],'recovery_loss_limit')
        self.v['okx'].place.assert_not_called()

    def test_completed_trade_does_not_depend_on_recovery_policy(self):
        self.r['orders']['sell']=order('old','0.999','10.989',fee='0.010989')
        with patch('quant_trader.execution.cross_recovery.policy',side_effect=ValueError('invalid config')) as policy:
            recover(self.r,self.v,self.path,None,automatic=True)
        self.assertEqual(self.r['state'],'paired')
        policy.assert_not_called()
        self.v['okx'].place.assert_not_called()
