"""Read-only performance service over strategy-owned ledgers.

The identity includes strategy, environment and instance. Each adapter keeps its
own accounting rules; this service never estimates profit from account balances.
"""
from decimal import Decimal
import time

from quant_trader.storage import database as connect_database
from quant_trader.runtime_paths import PATHS
from . import basis_performance, cross_performance


class PerformanceService:
    def __init__(self, paths=PATHS):
        self.paths = paths

    def strategies(self):
        rows = []
        root = self.paths.var / "strategies"
        for path in sorted(root.glob("cash-and-carry/demo/okx-*/basis.sqlite3")):
            instance = path.parent.name
            if instance.removeprefix("okx-").isdigit():
                rows.append(dict(id=f"cash-and-carry/demo/{instance}",
                                 name=f"BTC 期现套利 · {instance}", currency="USD"))
        for env, asset in (("demo", "BTC"), ("paper", "PAXG")):
            instances = {"binance-okx-main"}
            instances.update(p.parent.name for p in root.glob(f"cross-spot/{env}/*/performance.sqlite3"))
            for instance in sorted(instances):
                rows.append(dict(id=f"cross-spot/{env}/{instance}",
                                 name=f"{asset} 跨平台 · {env} · {instance}", currency="USDT"))
        return rows

    def history(self, strategy, *, start=None, end=None):
        if any(value is not None and (type(value) is not int or value < 0) for value in (start, end)):
            raise ValueError("起止时间须为非负毫秒时间戳")
        if start is not None and end is not None and start > end:
            raise ValueError("起始时间不能晚于结束时间")
        metadata = next((row for row in self.strategies() if row["id"] == strategy), None)
        if metadata is None:
            raise KeyError(strategy)
        name, env, instance = strategy.split("/")
        if name == "cash-and-carry":
            account = instance.removeprefix("okx-")
            path = self.paths.basis_demo(account)
            with connect_database(path, readonly=True) as db:
                db.execute("BEGIN")
                result = basis_performance.performance(db, "OKX_DEMO/" + account, int(time.time() * 1000))
        else:
            result = cross_performance.read("BTC" if env == "demo" else "PAXG", self.paths,
                                            instance=instance, full_history=True)
        if result is None:
            return dict(**metadata, performance=None)
        # Totals describe the latest valuation. Only history is range-filtered.
        # Keep the original baseline, even if the requested range starts later.
        points = [dict(point, pnl=str(Decimal(point["value"]) - Decimal(result["budget"])))
                  for point in result["points"]
                  if (start is None or point["ts"] >= start) and (end is None or point["ts"] <= end)]
        history = result.get("history", [dict(ts=p["ts"], equity=p["value"], pnl=p["pnl"]) for p in points])
        history = [point for point in history
                   if (start is None or point["ts"] >= start) and (end is None or point["ts"] <= end)]
        return dict(**metadata, performance=dict(result, points=points, history=history))
