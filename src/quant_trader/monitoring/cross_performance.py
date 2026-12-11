"""Strategy-only cross-venue P&L and durable valuation samples.

The trading journal is read-only. Samples are independent of browser requests.
Initial inventory is treated as allocated principal; its standalone market move
is excluded, so the curve isolates gains/losses caused by strategy trades.
"""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
import sqlite3
import time
import tomllib

from quant_trader.runtime_paths import PATHS, ROOT
from quant_trader.execution.cross_orders import entries

LOG = logging.getLogger(__name__)
ZERO = Decimal(0)
CONFIG = ROOT / "configs/local/strategy-capital.toml"


def millis(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


def journal(asset, paths=PATHS):
    """Return actual native-currency movements, never expected plan profits."""
    quote, base, uncertain = ZERO, ZERO, False
    first_ts = None
    reference = None
    if asset == "BTC":
        records = [json.loads(p.read_text()) for p in paths.cross_journal("demo").glob("*.json")]
        records = sorted((r for r in records if r.get("asset") == asset and r.get("mode") in ("open", "drill")),
                         key=lambda r: r["books"]["binance"]["received_at"])
        for row in records:
            if first_ts is None:
                first_ts = millis(row["books"]["binance"]["received_at"])
                reference = book_mark(row["books"])
            uncertain |= row.get("state") == "attention"
            for _, side, order in entries(row):
                if not order:
                    uncertain = True
                    continue
                fills = order.get("fills", [])
                if sum((Decimal(str(f[1])) for f in fills), ZERO) != Decimal(str(order.get("qty", 0))):
                    uncertain = True
                if not order.get("terminal"):
                    uncertain = True
                seen = set()
                for fill_id, qty, amount, ccy, fee in fills:
                    if str(fill_id) in seen:
                        raise ValueError("重复成交编号，需核对")
                    seen.add(str(fill_id))
                    sign = 1 if side == "buy" else -1
                    base += sign * Decimal(str(qty))
                    quote -= sign * Decimal(str(amount))
                    if ccy == asset:
                        base -= Decimal(str(fee))
                    elif ccy == "USDT":
                        quote -= Decimal(str(fee))
                    elif Decimal(str(fee)):
                        raise ValueError("手续费币种尚无估值")
            # plan.rebalance is an estimate, not proof of an actual transfer fee.
    else:
        if paths.paper_wallet.exists():
            with closing(sqlite3.connect(paths.paper_wallet.as_uri()+"?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT ts,snapshot FROM trades ORDER BY id").fetchall()
            for ts, raw in rows:
                record = json.loads(raw)
                if first_ts is None:
                    first_ts, reference = millis(ts), book_mark(record["books"])
                plan = next(p for p in record["plans"] if p["buy"] == record["buy"])
                for delta in plan["delta"].values():
                    quote += Decimal(str(delta.get("USDT", 0)))
                    base += Decimal(str(delta.get(asset, 0)))
    return dict(quote=quote, base=base, uncertain=uncertain, first_ts=first_ts, reference=reference)


def book_mark(books):
    # Same market environments as the executor; a common mark avoids treating
    # inventory relocation between venues as an instant valuation gain.
    mids = [(Decimal(str(b["bids"][0][0])) + Decimal(str(b["asks"][0][0]))) / 2
            for b in books.values()]
    if not mids or any(not m.is_finite() or m <= 0 for m in mids):
        raise ValueError("无有效估值价格")
    return sum(mids, ZERO) / len(mids)


def allocation(asset, path=CONFIG):
    config = tomllib.loads(path.read_text()) if path.exists() else {}
    section = config.get("cross_btc" if asset == "BTC" else "cross_paxg")
    if section is None:
        # Existing paper strategy starts with this explicitly allocated wallet.
        return None if asset == "BTC" else {"quote": "200", "base": "0.04"}
    result = {key: str(section.get(key, "0")) for key in ("quote", "base")}
    for value in result.values():
        n = Decimal(value)
        if not n.is_finite() or n < 0:
            raise ValueError("策略分配资金须为非负数")
    if not any(Decimal(v) for v in result.values()):
        raise ValueError("策略分配资金不能全为零")
    return result


def database(asset, paths=PATHS):
    env = "demo" if asset == "BTC" else "paper"
    return paths.strategy("cross-spot", env, "binance-okx-main") / "performance.sqlite3"


def sample(asset, price, at, *, paths=PATHS, config=CONFIG):
    flows = journal(asset, paths)
    allocated = allocation(asset, config)
    path = database(asset, paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=2)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS baseline(id INTEGER PRIMARY KEY CHECK(id=1),
                ts INTEGER, capital TEXT, allocation TEXT, reference TEXT);
            CREATE TABLE IF NOT EXISTS samples(ts INTEGER PRIMARY KEY, equity TEXT,
                pnl TEXT NOT NULL, price TEXT NOT NULL, uncertain INTEGER NOT NULL);
        """)
        baseline = db.execute("SELECT capital,allocation FROM baseline WHERE id=1").fetchone()
        if baseline is None and allocated is not None:
            reference = flows["reference"] or price
            capital = Decimal(allocated["quote"]) + Decimal(allocated["base"]) * reference
            db.execute("INSERT INTO baseline VALUES(1,?,?,?,?)",
                       (flows["first_ts"] or at, str(capital), json.dumps(allocated, sort_keys=True), str(reference)))
        elif baseline is not None:
            if allocated != json.loads(baseline[1]):
                raise ValueError("分配资金已变更，须登记资金流后再更新估值")
            capital = Decimal(baseline[0])
        else:
            capital = None
        pnl = flows["quote"] + flows["base"] * price
        db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?)",
                   (at, None if capital is None else str(capital + pnl), str(pnl), str(price), int(flows["uncertain"])))
        db.commit()


def read(asset, paths=PATHS):
    path = database(asset, paths)
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
        db.execute("BEGIN")
        baseline = db.execute("SELECT ts,capital FROM baseline WHERE id=1").fetchone()
        rows = db.execute("SELECT ts,equity,pnl,uncertain FROM samples ORDER BY ts").fetchall()
    if not rows:
        return None
    latest = rows[-1]
    # Keep one sample per hour for older data while retaining the most recent
    # day at collection resolution. Persisted samples remain untouched.
    selected = {}
    for row in rows:
        bucket = row[0] if row[0] >= latest[0] - 86400_000 else row[0] // 3600_000 * 3600_000
        selected[bucket] = row
    points = []
    for ts, equity, _, uncertain in selected.values():
        if equity is not None:
            points.append(dict(ts=ts, value=equity, gap=bool(points and ts-points[-1]["ts"] > 3*3600_000)))
    return dict(start=baseline[0] if baseline else None, budget=baseline[1] if baseline else None,
                pnl=latest[2], asof=latest[0], pending=bool(latest[3]), points=points,
                stale=int(time.time()*1000)-latest[0] > 180_000)


def collect(stop):
    # Import adapters only in the sampler, never while rendering an HTTP page.
    from quant_trader.execution.cross_spot import capture, public_paper
    from quant_trader.gateways.binance.cross_spot import BinanceSpot
    from quant_trader.gateways.okx.cross_spot import OKXSpot
    venues = None
    while not stop.is_set():
        for asset in ("BTC", "PAXG"):
            try:
                if asset == "BTC":
                    if venues is None:
                        venues = {"binance": BinanceSpot(asset), "okx": OKXSpot(asset)}
                    books = capture({key: venue.book for key, venue in venues.items()})
                else:
                    books = public_paper("PAXG", Decimal("0.002"), ZERO)["books"]
                sample(asset, book_mark(books), int(time.time()*1000))
            except Exception as exc:
                LOG.warning("跨平台权益采样失败 %s: %s", asset, type(exc).__name__)
        stop.wait(60)
