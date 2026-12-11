import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from quant_trader.notifications.cross_spot import CrossNotifications


class CrossNotificationsTest(unittest.TestCase):
    def test_backfill_restart_and_paper_cursor(self):
        with TemporaryDirectory() as tmp, sqlite3.connect(":memory:") as db:
            directory = Path(tmp)
            plan = dict(buy="binance",sell="okx",qty="0.00012",net="0.02")
            trade = dict(id="demo",asset="BTC",mode="drill",state="paired",plan=plan,
                         net_usdt_at_buy_price="-0.012")
            (directory/"demo.json").write_text(json.dumps(trade))
            db.execute("CREATE TABLE trades (id INTEGER PRIMARY KEY, snapshot TEXT)")
            db.execute("INSERT INTO trades VALUES (1,?)",(json.dumps({"plans":[plan],"buy":"binance"}),))
            service = Mock()
            service.publish.return_value = True
            def worker():
                worker = CrossNotifications.__new__(CrossNotifications)
                worker.directory = directory
                worker.service = service
                return worker
            worker().collect(db)
            worker().collect(db)
            self.assertEqual(service.publish.call_count,2)
            events = [c.args[0] for c in service.publish.call_args_list]
            self.assertIn("历史补发",events[0].title)
            self.assertIn("纸上成交",events[1].title)
