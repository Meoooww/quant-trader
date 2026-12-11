"""One durable decision and an append-only order/fill journal per simulated pair."""
import json
import sqlite3
import time
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from quant_trader.notifications.models import Notification
from quant_trader.strategies.btc_basis import dec, evaluate, number, positive, stamp, treasury


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=number)


def client_id(trade, leg):
    return "qt" + sha256(f"{trade}/{leg}".encode()).hexdigest()[:28]


class Position:
    def __init__(self, plan, start):
        self.plan = plan
        self.start = start
        self.currency = plan.get("currency", "USDT")
        self.spot = self.short = self.short_cost = dec(0)
        self.spot_flow = self.future_pnl = self.fees = dec(0)
        self.margin = dec(plan["margin"])
        self.transferred = dec(0)
        self.orders = {}
        self.warning = self.liquidated = self.delivered = False
        self.close = None
        self.spot_mark = self.future_mark = None
        self.fill_deltas = []

    @property
    def exposure(self):
        return self.spot - self.short

    @property
    def pending(self):
        return [oid for oid, order in self.orders.items() if order["status"] in ("pending", "unknown")]

    def report(self):
        cash = dec(self.plan["capital"]) + self.spot_flow + self.future_pnl - self.fees
        margin = self.margin if self.short else dec(0)
        net = dec(0)
        since = None
        exposed_ms = 0
        ever_paired = False
        for ts, change, paired in sorted(self.fill_deltas, key=lambda row: row[0]):
            net += change
            if net and since is None:
                since = ts
            if since is not None and not net:
                exposed_ms += ts - since
                since = None
            ever_paired |= paired
        return dict(unhedged_since=since, completed_unhedged_ms=exposed_ms, ever_paired=ever_paired, spot_btc=self.spot, short_btc=self.short, exposure_btc=self.exposure,
                    currency=self.currency, **{f"cash_{self.currency.lower()}":cash}, spot_cash_flow=self.spot_flow, future_pnl=self.future_pnl,
                    cash_outside_margin=cash-margin,
                    quote_fees=self.fees, pending=self.pending, orders=self.orders,
                    **{f"spot_value_{self.currency.lower()}": None if self.spot_mark is None else self.spot*self.spot_mark},
                    margin_allocation=margin, reserve_left=dec(self.plan["reserve"])-self.transferred,
                    warning=self.warning, liquidated=self.liquidated, settlement=self.close)

    def apply(self, kind, data, ts):
        if self.close:
            raise ValueError("交易已结清")
        if kind == "order":
            oid = data["oid"]
            if oid in self.orders or data["leg"] not in ("spot", "future") or data["side"] not in ("buy", "sell"):
                raise ValueError("Invalid order")
            self.orders[oid] = dict(**data, filled=dec(0), remaining=positive(data["qty"]), status="pending")
            if data.get("source") == "recovery":
                return f"提交减仓 {data['order_type']}，{data['leg']} {data['side']} {data['qty']}，{data['reason']}"
        elif kind == "risk":
            return data["message"]
        elif kind == "fill":
            before = self.exposure
            message = self.fill(data)
            self.fill_deltas.append((int(data.get("exchange_ts", ts)), self.exposure-before,
                                     bool(self.spot and self.spot == self.short)))
            return message
        elif kind == "status":
            order = self.orders[data["oid"]]
            status = data["status"]
            if status not in ("rejected", "cancelled", "unknown", "filled", "pending"):
                raise ValueError("Invalid order status")
            if status == "filled" and order["remaining"]:
                raise ValueError("缺少逐笔成交，需核对")
            if order["status"] == "filled" and status != "filled":
                raise ValueError("终态回报矛盾")
            order["status"] = status
            if status in ("rejected", "cancelled", "unknown"):
                label = {"rejected": "拒单", "cancelled": "已撤单", "unknown": "委托状态未知"}[status]
                return f"{label} {data.get('reason', '')} {self.exposure_text()}"
        elif kind == "transfer":
            amount = positive(data["amount"])
            if self.transferred + amount > dec(self.plan["reserve"]):
                raise ValueError("划转超过预留现金")
            self.transferred += amount
            self.margin += amount
        elif kind == "paired":
            qty = positive(data["qty_btc"])
            if self.pending or self.spot != qty or self.short != qty:
                raise ValueError("两腿成交尚未匹配")
            return f"已核对双腿配平，现货和期货空头各 {number(qty)} BTC，净敞口 0 BTC"
        elif kind == "mark":
            self.spot_mark = positive(data["spot_px"])
            self.future_mark = positive(data["px"])
            equity = dec(data["equity"])
            maintenance = positive(data["maintenance"])
            threshold = maintenance * positive(self.plan["warn_ratio"])
            warning = equity <= threshold
            crossed = warning and not self.warning
            self.warning = warning
            if crossed:
                return f"保证金预警 权益 {number(equity)} 维持保证金 {number(maintenance)} 预警缺口 {number(threshold-equity)} {self.currency}"
        elif kind in ("delivery", "liquidation"):
            if not self.short or self.pending or (kind == "delivery" and ts < self.plan["expiry"]):
                raise ValueError("合约持仓、委托或结算时间不符")
            price = positive(data["px"])
            self.future_pnl += self.short_cost - self.short * price
            self.margin += self.short_cost - self.short * price - dec(data["fee"])
            self.fees += dec(data["fee"])
            self.short = self.short_cost = dec(0)
            self.liquidated = kind == "liquidation"
            self.delivered = kind == "delivery"
            return ("模拟强平" if self.liquidated else "合约到期交割") + " " + self.exposure_text()
        elif kind == "close":
            if self.spot or self.short or self.pending:
                raise ValueError("尚有持仓或委托")
            fx = positive(data["fx"])
            capital = dec(self.plan["capital"])
            principal = capital * dec(self.plan["fx"])
            end_balance = capital + self.spot_flow + self.future_pnl - self.fees
            net = end_balance * fx - principal
            bond = treasury(principal, self.plan["rate"], self.start, ts)
            self.close = dict(spot_pnl=self.spot_flow, future_pnl=self.future_pnl, fees=self.fees,
                              **{f"cash_{self.currency.lower()}":end_balance}, end_usd=end_balance*fx, net_usd=net,
                              bond_usd=bond, edge_usd=net-bond, end_ts=ts, fx=fx)
            return (f"已核对空仓，净{'赚' if net >= 0 else '亏'} {number(abs(net))} 美元，"
                    f"比短债{'多' if net >= bond else '少'} {number(abs(net-bond))} 美元")
        elif kind == "residual":
            if (self.pending or self.short or self.spot <= 0 or self.spot != dec(data["spot_btc"])
                    or not 0 < dec(data["residual_usd"]) < positive(data["tolerance_usd"])):
                raise ValueError("尾差尚未确认或超过限额")
        elif kind != "reconcile":
            raise ValueError(f"Unknown event {kind}")
        return None

    def exposure_text(self):
        q = self.exposure
        if self.pending and not q:
            return "委托待确认，敞口未知"
        if not q and not self.spot and not self.short:
            return "本地无持仓，待核对账户"
        return f"尚有 {number(abs(q))} BTC {'多头' if q>0 else '空头'}未对冲" if q else "本地两腿成交量匹配，待核对账户"

    def fill(self, data):
        order = self.orders[data["oid"]]
        size, price, fee = positive(data["qty"]), positive(data["px"]), dec(data["fee"])
        if size > order["remaining"]:
            raise ValueError("成交量超过委托量")
        sign = 1 if order["side"] == "buy" else -1
        if order["leg"] == "spot":
            self.spot += sign * size
            self.spot_flow -= sign * size * price
            self.spot_mark = price
        else:
            btc = size * positive(self.plan["btc_per_contract"])
            if sign < 0:
                self.short += btc
                self.short_cost += btc * price
            else:
                if btc > self.short:
                    raise ValueError("买回超过空头持仓")
                cost = self.short_cost * btc / self.short
                self.future_pnl += cost - btc * price
                self.margin += cost - btc * price
                self.short_cost -= cost
                self.short -= btc
        if data["fee_ccy"] == "BTC" and order["leg"] == "spot":
            self.spot -= fee
        elif data["fee_ccy"] == self.currency:
            self.fees += fee
            if order["leg"] == "future":
                self.margin -= fee
        else:
            raise ValueError("手续费币种需人工核对")
        if self.spot < 0:
            raise ValueError("现货卖出超过可用持仓")
        order["filled"] += size
        order["remaining"] -= size
        if not order["remaining"]:
            order["status"] = "filled"
        if order.get("source") == "recovery" and order.get("reference_px"):
            adverse = (price - dec(order["reference_px"])) * sign
            order["slippage_quote"] = order.get("slippage_quote", dec(0)) + adverse * size * (positive(self.plan["btc_per_contract"]) if order["leg"] == "future" else 1)
        leg = "现货" if order["leg"] == "spot" else "合约"
        side = "买入" if sign == 1 else "卖出"
        unit = "BTC" if order["leg"] == "spot" else "张"
        return f"{leg}{side}成交 {number(size)} {unit}，{self.exposure_text()}"


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trades(
                  id TEXT PRIMARY KEY, scope TEXT NOT NULL, active INTEGER NOT NULL,
                  start INTEGER NOT NULL, input TEXT NOT NULL, decision TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active ON trades(scope) WHERE active=1;
                CREATE TABLE IF NOT EXISTS events(
                  seq INTEGER PRIMARY KEY, trade TEXT NOT NULL REFERENCES trades(id),
                  key TEXT NOT NULL, kind TEXT NOT NULL, ts INTEGER NOT NULL,
                  received INTEGER NOT NULL, data TEXT NOT NULL, notice TEXT, published INTEGER DEFAULT 0,
                  UNIQUE(trade,key));
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def decide(self, trade, scope, plan, spot, future, now):
        result = evaluate(plan, spot, future, now)
        inputs = encode(dict(plan=plan, spot=spot, future=future))
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM trades WHERE id=?", (trade,)).fetchone()
            if existing:
                if existing["input"] != inputs or existing["scope"] != scope or existing["start"] != now:
                    raise ValueError("交易编号已用于另一决策")
                return json.loads(existing["decision"])
            if plan.get("entry_block"):
                result["reason"] = plan["entry_block"] + ("；" + result["reason"] if result["reason"] else "")
            if db.execute("SELECT id FROM trades WHERE scope=? AND active=1", (scope,)).fetchone():
                result["reason"] = "已有交易待结清"
            db.execute("INSERT INTO trades VALUES(?,?,?,?,?,?)",
                       (trade, scope, not result["reason"], now, inputs, encode(result)))
            if not result["reason"]:
                for leg, side, qty in (("spot","buy",plan.get("spot_order_qty",plan["qty"])), ("future","sell",
                                       dec(plan["qty"])/positive(plan["btc_per_contract"]))):
                    if leg == "future" and plan.get("execution") == "spot-first":
                        continue
                    oid = client_id(trade, leg)
                    self._insert(db, trade, "order:"+oid, "order", now,
                                 dict(oid=oid,leg=leg,side=side,qty=number(qty),source="strategy"), None)
        return result

    def active(self, scope):
        with self.connection() as db:
            row = db.execute("SELECT id FROM trades WHERE scope=? AND active=1",(scope,)).fetchone()
            return row["id"] if row else None

    def _load(self, db, trade):
        row = db.execute("SELECT * FROM trades WHERE id=?", (trade,)).fetchone()
        if not row:
            raise ValueError("找不到交易编号")
        inputs = json.loads(row["input"])
        state = Position(inputs["plan"], row["start"])
        events = []
        for event in db.execute("SELECT * FROM events WHERE trade=? ORDER BY seq", (trade,)):
            item = dict(event)
            item["data"] = json.loads(item["data"])
            state.apply(item["kind"], item["data"], item["ts"])
            events.append(item)
        return row, state, events

    def inspect(self, trade):
        with self.connection() as db:
            row, state, events = self._load(db, trade)
            return dict(id=trade, scope=row["scope"], input=json.loads(row["input"]),
                        decision=json.loads(row["decision"]), position=state.report(), events=events)

    def state(self, trade):
        with self.connection() as db:
            return self._load(db, trade)[1]

    @staticmethod
    def _insert(db, trade, key, kind, ts, data, notice):
        db.execute("INSERT INTO events(trade,key,kind,ts,received,data,notice) VALUES(?,?,?,?,?,?,?)",
                   (trade,key,kind,ts,time.time_ns()//1_000_000,encode(data),notice))

    def record(self, trade, key, kind, ts, **data):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT kind,data FROM events WHERE trade=? AND key=?", (trade,key)).fetchone()
            if old:
                if old["kind"] != kind or old["data"] != encode(data):
                    raise ValueError("同一事件编号对应不同内容，需核对")
                return False
            row, state, _ = self._load(db, trade)
            if not row["active"] or ts < row["start"]:
                raise ValueError("交易未开始或已结束")
            message = state.apply(kind, data, ts)
            notice = None
            # Confirmed zero-fill cancellations/rejections and empty closes stay in the ledger only.
            if kind == "close" or (kind == "status" and data["status"] in ("rejected", "cancelled")):
                if not any(order["filled"] for order in state.orders.values()):
                    message = None
            if message:
                category = "trade"
                if kind in ("risk", "mark", "liquidation") or (kind == "status" and data["status"] == "unknown"):
                    category = "alert"
                elif kind == "status" and data["status"] == "rejected":
                    category = "error"
                n = Notification.create([row["scope"], trade, key],
                    {"risk":"模拟 BTC · 敞口核对", "paired":"模拟 BTC · 双腿已配平", "close":"模拟 BTC · 已退出空仓"}.get(kind, f"模拟 BTC · {stamp(state.plan['expiry'])[:10]}"),
                    f"{stamp(ts)} {message}\n交易 {trade} {data.get('oid','')}", priority=int(kind == "risk"),
                    category=category)
                notice = n.to_json()
            self._insert(db, trade, key, kind, ts, data, notice)
            if kind in ("close", "residual"):
                db.execute("UPDATE trades SET active=0 WHERE id=?", (trade,))
            return True

    def publish(self, service, trade):
        with self.connection() as db:
            rows = db.execute("SELECT seq,notice FROM events WHERE trade=? AND notice IS NOT NULL AND published=0",
                              (trade,)).fetchall()
        for row in rows:
            n = Notification(**json.loads(row["notice"]))
            if service.publish(n) or service.store.rows(n.event_id):
                with self.connection() as db:
                    db.execute("UPDATE events SET published=1 WHERE seq=?", (row["seq"],))
