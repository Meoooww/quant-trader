import copy
import json
from support import Case, D, Mock, order, trade

from quant_trader.execution import cross_spot as spot, cross_orders
from quant_trader.execution.cross_recovery import recover


class RecoveryTest(Case):
    def setUp(self):
        super().setUp()
        self.path = self.root / ('a'*24+'.json')
        self.r = trade(buy="binance", sell="okx", orders={
            "buy":order("buy", "1", "10", ccy="BTC", fee="0.001"), "sell":order("old", "0", "0")})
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

    def test_no_inventory_or_account_mismatch_never_submits(self):
        self.v['okx'].prepare.return_value['account']='wrong'
        self.run_recovery()
        self.assertEqual(self.r['attention_reason'],'account_mismatch')
        self.v['okx'].place.assert_not_called()

    def test_duplicate_exchange_order_is_rejected(self):
        self.r['recoveries']=[dict(side='sell',client_order_id='earlier',order=copy.deepcopy(self.r['orders']['sell']))]
        with self.assertRaisesRegex(ValueError,'重复'):
            spot.settle(self.r)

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
