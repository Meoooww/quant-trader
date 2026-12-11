import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from quant_trader.notifications.cross_spot import CrossNotifications, btc_notice


class CrossNotificationsTest(unittest.TestCase):
    def test_retained_spot_notice_does_not_claim_both_legs_filled(self):
        notice = btc_notice(dict(id="small", mode="open", state="paired", retained_spot=True,
            inventory_change="0.0000001", net_usdt_at_buy_price="-0.00001",
            plan=dict(buy="binance", sell="okx", qty="0.0000001")))
        self.assertIn("留现货", notice.title)
        self.assertIn("0.0000001 BTC", notice.body)
        self.assertNotIn("双腿成交", notice.title)
        self.assertNotIn("已配平", notice.body)
        self.assertEqual(notice.category, "trade")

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


    def test_accounting_revision_alerts_after_paired_and_prior_attention(self):
        with TemporaryDirectory() as tmp, sqlite3.connect(":memory:") as db:
            directory = Path(tmp)
            trade = dict(id="demo",asset="BTC",mode="open",state="attention",
                         plan=dict(buy="binance",sell="okx",qty="1"))
            path = directory/"demo.json"
            worker = CrossNotifications.__new__(CrossNotifications)
            worker.directory = directory
            worker.service = Mock()
            worker.service.publish.return_value = True
            for state in ("attention", "paired", "attention"):
                trade["state"] = state
                if state == "paired":
                    trade.update(net_usdt_at_buy_price="0.001",pnl_estimated=True,accounting_pending=True)
                elif trade.get("pnl_estimated"):
                    trade.update(attention_reason="residual_after_accounting",residual_usdt="0.02")
                path.write_text(json.dumps(trade))
                worker.collect(db)
            self.assertEqual(worker.service.publish.call_count, 3)
            notices = [c.args[0] for c in worker.service.publish.call_args_list]
            self.assertEqual(len({n.event_id for n in notices}), 3)
            self.assertIn("估算", notices[1].body)
            self.assertIn("尾差超限", notices[2].body)
            self.assertEqual([n.category for n in notices], ["alert", "trade", "alert"])
            worker.collect(db)
            self.assertEqual(worker.service.publish.call_count, 3)
