from support import Case
from decimal import Decimal
import sqlite3

from quant_trader.monitoring.performance import PerformanceService
from quant_trader.runtime_paths import RuntimePaths


class PerformanceServiceTest(Case):
    def setUp(self):
        super().setUp()
        self.paths = RuntimePaths(self.root)
        self.service = PerformanceService(self.paths)

    def record(self, env, instance, pnl, budget="100"):
        folder = self.paths.strategy("cross-spot", env, instance)
        folder.mkdir(parents=True)
        with sqlite3.connect(folder / "performance.sqlite3") as db:
            db.execute("CREATE TABLE baseline(id INTEGER, ts INTEGER, capital TEXT)")
            db.execute("CREATE TABLE samples(ts INTEGER, equity TEXT, pnl TEXT, uncertain INTEGER)")
            if budget:
                db.execute("INSERT INTO baseline VALUES(1,1000,?)", (budget,))
            for ts in (1000, 2000):
                db.execute("INSERT INTO samples VALUES(?,?,?,0)",
                           (ts, str(Decimal(budget) + Decimal(pnl)) if budget else None, pnl))

    def test_environment_instance_and_time_range_stay_isolated(self):
        self.record("demo", "first", "2")
        self.record("demo", "second", "40")
        self.record("paper", "first", "-9")
        before = {p: p.read_bytes() for p in self.paths.var.rglob("*.sqlite3")}
        for identity, pnl in (("demo/first", "2"), ("demo/second", "40"), ("paper/first", "-9")):
            report = self.service.history("cross-spot/" + identity, start=2000, end=2000)
            result = report["performance"]
            self.assertEqual(result["pnl"], pnl)
            self.assertEqual(result["budget"], "100")
            self.assertEqual([p["ts"] for p in result["history"]], [2000])
            self.assertEqual(result["points"][0]["pnl"], pnl)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        with self.assertRaises(KeyError):
            self.service.history("cross-spot/demo/../../outside")
        with self.assertRaises(ValueError):
            self.service.history("cross-spot/demo/first", start=2000, end=1000)

    def test_pnl_history_survives_without_allocated_principal(self):
        self.record("demo", "unallocated", "3.25", budget=None)
        result = self.service.history("cross-spot/demo/unallocated")["performance"]
        self.assertIsNone(result["budget"])
        self.assertEqual(result["points"], [])
        self.assertEqual([p["pnl"] for p in result["history"]], ["3.25", "3.25"])
        self.assertIsNone(self.service.history("cross-spot/paper/binance-okx-main")["performance"])

    def test_basis_scope_uses_its_original_budget_and_ledger(self):
        path = self.paths.basis_demo("123")
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.executescript('''CREATE TABLE trades(id TEXT,scope TEXT,start INTEGER,input TEXT);
                CREATE TABLE events(seq INTEGER,trade TEXT,kind TEXT,ts INTEGER,data TEXT);
                INSERT INTO trades VALUES('ours','OKX_DEMO/123',1000,'{"plan":{"budget_usd":"800"}}');
                INSERT INTO trades VALUES('foreign','OTHER',500,'{"plan":{"budget_usd":"99999"}}');''')
        result = self.service.history("cash-and-carry/demo/okx-123")["performance"]
        self.assertEqual(result["budget"], "800")
        self.assertEqual(result["pnl"], "0")
        self.assertEqual(result["start"], 1000)
