import unittest
from unittest.mock import Mock, patch

from quant_trader.execution.basis_watch import Watch


class WatchRules(unittest.TestCase):
    def setUp(self):
        self.gw = Mock()
        self.gw.api.return_value = [{"uid":"123"}]
        self.watch = Watch(self.gw, Mock(), {"next_equity":10**15}, 1000, "BTC-USD_UM-261225")

    @patch("quant_trader.execution.basis_watch.prepare")
    @patch("quant_trader.execution.basis_watch.ledger_for")
    @patch("quant_trader.execution.basis_watch.pending_notifications")
    def test_finished_never_opens(self, pending, ledger, prepare):
        ledger.return_value.active.return_value = None
        self.assertEqual(self.watch.tick()[0], "finished")
        prepare.assert_not_called()

    @patch("quant_trader.execution.basis_watch.reconcile")
    @patch("quant_trader.execution.basis_watch.prepare")
    @patch("quant_trader.execution.basis_watch.ledger_for")
    @patch("quant_trader.execution.basis_watch.pending_notifications")
    def test_residual_reports_finished_trade_without_exposure_warning(self,pending,ledger,prepare,reconcile):
        ledger.return_value.active.return_value = "original"
        reconcile.return_value = dict(id="original",decision={"reason":""},
            events=[dict(kind="reconcile",data=dict(matches=True,residual_accepted=True,spot_btc="0.00000000989"))],
            position={"pending":[],"short_btc":0,"exposure_btc":"0.00000000989"})
        mode, detail = self.watch.tick()
        self.assertEqual(mode,"residual")
        self.assertIn("可继续开仓", detail)
        prepare.assert_not_called()
        reconcile.assert_called_once()

    @patch("quant_trader.execution.basis_watch.reconcile")
    @patch("quant_trader.execution.basis_watch.prepare")
    @patch("quant_trader.execution.basis_watch.ledger_for")
    @patch("quant_trader.execution.basis_watch.pending_notifications")
    def test_after_deadline_existing_exposure_keeps_reconciling(self,pending,ledger,prepare,reconcile):
        ledger.return_value.active.return_value = "original"
        reconcile.return_value = dict(id="original",decision={"reason":""},events=[],
                                      position={"pending":[],"exposure_btc":"0.04"})
        self.assertEqual(self.watch.tick()[0],"attention")
        prepare.assert_not_called()
