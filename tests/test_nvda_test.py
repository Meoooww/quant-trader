from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from vnpy.trader.constant import Direction, OrderType, Status
from quant_trader.strategies import nvda_test as mod


class MarketRoundTripTest(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(mod, "get_file_path", return_value=Path(directory)/"state.json"))
        self.clock = self.enterContext(patch.object(mod, "time", return_value=1000))
        self.engine = Mock()
        self.engine.main_engine.get_contract.return_value.gateway_name = mod.GATEWAY
        self.gw = self.engine.main_engine.get_gateway.return_value
        self.gw.clear_to_send.return_value = True
        self.gw.send_order.side_effect = ["FUTU_PAPER.1", "FUTU_PAPER.2"]
        self.gw.order_state.return_value = None
        self.start()

    def start(self):
        self.s = mod.NvdaTestStrategy(self.engine, mod.NAME, "NVDA.SMART", {})
        self.s.on_start()
        self.s.trading = True

    def tick(self):
        self.s.next_check = 0
        self.s.tick_timer(None)

    def test_timer_starts_on_fill_and_survives_restart(self):
        self.tick()
        self.clock.return_value += 240
        self.tick()
        self.assertEqual(self.gw.send_order.call_count, 1)
        self.s.settle(Status.ALLTRADED, 1)
        self.clock.return_value += 179
        self.s.on_stop()
        self.start()
        self.tick()
        self.assertEqual(self.gw.send_order.call_count, 1)
        self.clock.return_value += 1
        self.tick()
        buy, sell = [c.args[0] for c in self.gw.send_order.call_args_list]
        self.assertEqual((buy.type, sell.type), (OrderType.MARKET, OrderType.MARKET))
        self.assertEqual((buy.direction, sell.direction), (Direction.LONG, Direction.SHORT))
        self.s.settle(Status.ALLTRADED, 1)
        self.tick()
        self.tick()
        self.assertEqual(self.s.stage, "done")
        self.assertEqual(self.gw.send_order.call_count, 2)

    def test_uncertain_buy_is_not_repeated(self):
        self.gw.send_order.side_effect = TimeoutError()
        self.tick()
        self.s.on_stop()
        self.start()
        self.tick()
        self.assertEqual(self.s.stage, "buy_intent")
        self.gw.send_order.assert_called_once()

    def test_existing_position_blocks_new_buy(self):
        self.gw.clear_to_send.return_value = False
        self.tick()
        self.gw.send_order.assert_not_called()
