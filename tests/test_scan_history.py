from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from quant_trader.monitoring.scan_history import record, today
from quant_trader.runtime_paths import RuntimePaths


class HistoryTest(unittest.TestCase):
    def test_retention_idempotence_and_environment_isolation(self):
        with TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            path = paths.scans("demo")
            now = datetime.now(timezone.utc)
            sample = dict(at=(now-timedelta(days=8)).isoformat(),action="scan",
                          plans=[dict(limit_net="0.02",blocked=["卖方现货库存不足"])])
            record(path,"BTC","0.1",sample,{"fees":{"okx":"0.001"}})
            fresh = dict(at=now.isoformat(),action="order",state="paired",id="sim-1",
                         plans=[dict(limit_net="0.02",blocked=[])])
            record(path,"BTC","0.1",fresh)
            record(path,"BTC","0.1",fresh)
            follow = dict(at=(now-timedelta(milliseconds=10)).isoformat(),action="reconcile",state="paired",id="sim-1")
            record(path,"BTC","0.1",follow)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("select count(*) from scans").fetchone()[0],2)
                self.assertEqual(db.execute("select sum(samples),sum(positive),sum(inventory_missed),sum(fills) from daily").fetchone(),(3,2,1,1))
            self.assertIsNone(today(paths.scans("paper"),"PAXG"))

    def test_missed_opportunity_keeps_context(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"scans.sqlite3"
            result = dict(at=datetime.now(timezone.utc).isoformat(),action="scan",
                          plans=[dict(limit_net="0.02",blocked=["纸上库存不足"])])
            record(path,"PAXG","1",result,{"wallet":{"okx":{"PAXG":0}}})
            with sqlite3.connect(path) as db:
                self.assertEqual(json.loads(db.execute("select evidence from scans").fetchone()[0])["wallet"]["okx"]["PAXG"],0)
