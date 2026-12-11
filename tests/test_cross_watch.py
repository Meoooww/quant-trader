import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from quant_trader.execution import cross_watch as watch
from quant_trader.execution.cross_spot import replay_paper


class WatchTest(unittest.TestCase):
    def test_paper_books_not_reused_and_inventory_limited(self):
        record = dict(asset="PAXG", qty="0.02",rebalance="0",rates={
            v:{"buy":"0.001","sell":"0.001"} for v in watch.spot.VENUES},
            books={"binance":{"last_update_id":1,"asks":[["20","1"]],"bids":[["19","1"]]},
                   "okx":{"seqId":2,"asks":[["23","1"]],"bids":[["22","1"]]}})
        record["plans"] = replay_paper(record)
        with sqlite3.connect(":memory:") as db:
            self.assertEqual(watch.paper_trade(db,record)["action"],"paper_fill")
            record["books"]["okx"]["seqId"] += 1
            self.assertEqual(watch.paper_trade(db,record)["action"],"scan")
            self.assertEqual(db.execute("SELECT count(*) FROM trades").fetchone()[0],1)

    def test_pending_manual_order_only_reconciled(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(watch.spot,"DIRECTORY",Path(tmp)):
            watch.spot.write(Path(tmp)/"original.json",{"id":"original","state":"attention"})
            with patch.object(watch.spot,"dispatch",return_value={"state":"attention","attempted":["buy"],
                              "mode":"drill"}) as call:
                self.assertEqual(watch.btc_scan()["state"],"attention")
                self.assertEqual(call.call_count,1)
                self.assertEqual(call.call_args.args[0].action,"sync")
