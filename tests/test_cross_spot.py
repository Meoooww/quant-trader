from quant_trader.execution import cross_spot as spot
from support import Case, D, Mock, order, trade


class CrossSpotTest(Case):
    def setUp(self):
        super().setUp()
        self.path = self.root / "trade.json"

    def paired(self):
        # No fee evidence yet: settlement must reserve the configured fees.
        return trade(orders={s:dict(order=s, terminal=True, qty="1", quote=q, fills=[])
                             for s, q in (("buy", "10"), ("sell", "11"))})

    def test_unknown_buy_blocks_sell_and_unknown_sell_only_queries_original_id(self):
        for side, venue in (("buy", "okx"), ("sell", "binance")):
            with self.subTest(side=side):
                venues = {v:Mock() for v in spot.VENUES}
                venues["okx"].status.return_value = dict(terminal=True, qty=D(1), fills=[])
                venues[venue].place.side_effect = TimeoutError
                record = trade()
                with self.assertRaises(TimeoutError):
                    spot.execute(record, venues, self.path)
                self.assertEqual(record["attempted"], ["buy"] if side == "buy" else ["buy", "sell"])
                if side == "buy":
                    venues["binance"].place.assert_not_called()
                else:
                    venues[venue].status.return_value = dict(terminal=True, qty=D(1), fills=[])
                    for _ in range(2):
                        spot.reconcile(record, venues)
                    venues[venue].place.assert_called_once()
                    venues[venue].status.assert_called_once_with("sell", record["id"]+"sell", include_fills=False)
                    venues["okx"].status.assert_called_once()
                    self.assertEqual(record["state"], "paired")

    def test_fee_reserve_and_retained_spot_threshold_boundaries(self):
        for long_only, threshold, expected in ((False,"0","attention"), (False,"0.011","attention"),
                (False,"0.011001","paired"), (True,"0.109","attention"), (True,"0.11","paired"), (True,"0.12","paired")):
            with self.subTest(long_only=long_only, threshold=threshold):
                record = trade(orders={"buy":order("buy", "0.01", "0.1", ccy="BTC", fills=False)}) if long_only else self.paired()
                record["residual_tolerance_usdt"] = threshold
                spot.settle(record)
                self.assertEqual(record["state"], expected)
                self.assertEqual(record["residual_usdt"], D("0.11" if long_only else "0.011"))
                if long_only:
                    self.assertEqual((record["retained_spot"], record["inventory_change"]), (expected == "paired", D("0.01")))

    def test_live_missing_zero_or_partial_sell_cannot_be_released_as_a_pair(self):
        for changes in (None, {"terminal":False}, {"qty":"0"}, {"qty":"0.5"}):
            for threshold in ("0.02", "100") if changes is None or changes.get("terminal") is False else ("0.02",):
                with self.subTest(changes=changes, threshold=threshold):
                    record = self.paired()
                    record["residual_tolerance_usdt"] = threshold
                    if changes is None:
                        del record["orders"]["sell"]
                    else:
                        record["orders"]["sell"].update(changes)
                    spot.settle(record)
                    self.assertEqual((record["state"], record["retained_spot"]), ("attention", False))

    def test_reserve_does_not_hide_quantity_mismatch(self):
        record = self.paired()
        record["orders"]["sell"].update(qty="0.999", quote="10.989")
        record["residual_tolerance_usdt"] = "0.005"
        spot.settle(record)
        self.assertEqual((record["inventory_change"], record["state"]), (0, "attention"))
