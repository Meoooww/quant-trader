"""NVDA opening-range breakout, for the dedicated US paper gateway."""
from datetime import datetime, time, timedelta
from math import isfinite
from time import monotonic
from zoneinfo import ZoneInfo
import json
import os

from vnpy.event import EVENT_TIMER
from vnpy.trader.constant import Status
from vnpy.trader.utility import get_file_path
from vnpy_ctastrategy import CtaTemplate

NY = ZoneInfo("America/New_York")
DATES = {"2026-11-30", "2026-12-01"}
GATEWAY = "FUTU_PAPER"
BOOK = "nvdaPaperBook"
NAME = "NVDA_ORB"


def entry_window(now):
    local = now.astimezone(NY)
    return local.date().isoformat() in DATES and time(9, 50) <= local.time() < time(11)


def levels_and_close(rows, now):
    """Futu US one-minute bars are labelled by their end time in New York."""
    start = now.replace(hour=9, minute=30, second=0, microsecond=0)
    boundary = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    bars = {}
    latest = None
    for row in rows:
        stamp = datetime.fromisoformat(str(row["time_key"])).replace(tzinfo=NY)
        stamp -= timedelta(minutes=1)
        latest = stamp if latest is None else max(stamp, latest)
        if start <= stamp < boundary:
            prices = tuple(float(row[k]) for k in ("low", "high", "close"))
            if all(isfinite(p) for p in prices) and 0 < prices[0] <= prices[2] <= prices[1]:
                bars[stamp] = prices
    opening = [bars.get(start + timedelta(minutes=i)) for i in range(15)]
    if not all(opening) or latest < boundary:
        return None
    low, high = min(b[0] for b in opening), max(b[1] for b in opening)
    last = [bars.get(boundary - timedelta(minutes=i)) for i in range(5, 0, -1)]
    if high <= low or not all(last):
        return None
    return low, high, last[-1][2]


class NvdaOpeningRangeStrategy(CtaTemplate):
    author = "quant-trader"
    parameters = []
    variables = ["stage", "lower", "upper", "reason"]
    stage = "未启动"
    lower = upper = 0.0
    reason = ""

    def on_init(self):
        self.write_log("NVDA 两日开盘突破，初始化完成")

    def on_start(self):
        self.enabled = False
        main = self.cta_engine.main_engine
        self.gw = main.get_gateway(GATEWAY)
        contract = main.get_contract(self.vt_symbol)
        if (self.strategy_name != NAME or self.vt_symbol != "NVDA.SMART"
                or not contract or contract.gateway_name != GATEWAY or not self.gw):
            self.write_log("需要 NVDA_ORB、NVDA.SMART 及已连接的 FUTU_PAPER 合约")
            return
        self.path = get_file_path("nvda_orb_20261130.json")
        self.state = json.loads(self.path.read_text()) if self.path.exists() else dict(
            stage="flat", lower=0, upper=0, reason="", day="", oid="", sent=0)
        self.save()
        self.last_health = 0
        self.bid = self.ask = self.book_time = self.last_poll = self.last_bars = 0
        self.boundary = self.cancel_at = None
        self.exit_reason = self.reason if self.stage == "selling" else ""
        self.next_submit = 0
        self.enabled = True
        main.event_engine.register(BOOK, self.on_book)
        main.event_engine.register(EVENT_TIMER, self.timer)
        self.write_log(f"已启动，恢复状态 {self.stage}")

    def restore(self):
        for key in ("stage", "lower", "upper", "reason"):
            setattr(self, key, self.state[key])
        self.pos = int(self.stage in ("long", "selling", "sell_intent"))

    def save(self, **updates):
        self.state.update(updates)
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w") as stream:
            json.dump(self.state, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(self.path)
        self.restore()
        self.put_event()

    def on_stop(self):
        if getattr(self, "enabled", False):
            self.enabled = False
            engine = self.cta_engine.main_engine.event_engine
            engine.unregister(BOOK, self.on_book)
            engine.unregister(EVENT_TIMER, self.timer)

    def on_book(self, event):
        if not self.enabled or not self.trading:
            return
        bid, ask, stamp = event.data
        self.bid, self.ask, self.book_time = bid, ask, stamp
        now = datetime.now(NY)
        if self.stage == "long" and self.fresh() and time(9,30) <= now.time() < time(16):
            if bid <= self.lower:
                self.exit_reason = "盘中下沿止损"
            elif bid >= 2*self.upper-self.lower:
                self.exit_reason = "区间止盈"
            if self.exit_reason:
                try:
                    self.submit(False, self.exit_reason, now)
                except Exception as exc:
                    self.write_log(f"平仓检查失败：{exc}")

    def fresh(self):
        return 0 < self.bid <= self.ask and monotonic()-self.book_time <= 5

    def submit(self, buy, reason, now):
        if not self.trading or not self.fresh() or monotonic() < self.next_submit:
            return
        if buy and (not entry_window(now) or self.stage != "flat"):
            return
        if not buy and self.stage != "long":
            return
        # Reconcile broker inventory and outstanding orders before each submission.
        self.next_submit = monotonic() + 3
        if not self.gw.clear_to_send(0 if buy else 1):
            return
        now = datetime.now(NY)
        if not self.fresh() or (buy and not entry_window(now)):
            return
        if not time(9,30) <= now.time() < time(16):
            return
        self.save(stage="buy_intent" if buy else "sell_intent", reason=reason,
                  sent=now.timestamp(), oid="")
        ids = self.buy(self.ask, 1) if buy else self.sell(self.bid, 1)
        if len(ids) != 1:
            self.write_log("委托结果不明，保留 intent，请核对模拟账户")
            return
        self.save(stage="buying" if buy else "selling", oid=ids[0])
        self.write_log(f"{reason} {ids[0]}")

    def on_order(self, order):
        if getattr(self, "enabled", False) and self.state["oid"] == order.vt_orderid:
            self.settle(order.status, order.traded)

    def settle(self, status, traded):
        if self.stage not in ("buying", "selling"):
            return
        if traded == 1:
            stage = "long" if self.stage == "buying" else "verify_flat"
        elif traded == 0 and status in (Status.CANCELLED, Status.REJECTED):
            stage = "skip_day" if self.stage == "buying" else "long"
        else:
            return
        self.save(stage=stage, oid="")
        self.write_log(f"订单回报 {status.value}，已成交 {traded}，状态 {stage}")

    def timer(self, event):
        if not self.enabled or not self.trading:
            return
        try:
            now = datetime.now(NY)
            if monotonic()-self.last_health >= 60:
                self.last_health = monotonic()
                self.write_log(f"HEALTH stage={self.stage} pos={self.pos} entry_window={entry_window(now)} "
                               f"book_fresh={self.fresh()} bid={self.bid} ask={self.ask} reason={self.reason}")
            self.step(now)
        except Exception as exc:
            # Custom event handlers run on the shared event thread.
            self.write_log(f"状态 {self.stage}，本次检查失败：{exc}")

    def step(self, now):
        day = now.date().isoformat()
        if self.stage in ("buying", "selling"):
            age = now.timestamp()-self.state["sent"]
            if monotonic()-self.last_poll >= 10:
                self.last_poll = monotonic()
                result = self.gw.order_state(self.state["oid"])
                if result:
                    self.settle(*result)
            if self.stage in ("buying", "selling") and (
                age >= 60 or (self.stage == "buying" and not entry_window(now))
            ) and (self.cancel_at is None or monotonic()-self.cancel_at >= 15):
                self.cancel_at = monotonic()
                self.gw.cancel_by_id(self.state["oid"])
            return
        if self.stage == "verify_flat":
            if monotonic()-self.last_poll >= 10:
                self.last_poll = monotonic()
                if self.gw.clear_to_send(0):
                    self.save(stage="done")
            return
        if self.stage not in ("flat", "long", "skip_day"):
            return
        if self.stage == "long" and (day != self.state["day"] or now.time() >= time(15,45)):
            self.exit_reason = "到期平仓"
        if self.stage == "long" and self.exit_reason:
            if time(9,30) <= now.time() < time(16):
                self.submit(False, self.exit_reason, now)
            return
        if self.stage != "long" and not entry_window(now):
            return
        if self.stage == "skip_day" and self.state["day"] == day:
            return
        boundary = now.replace(minute=now.minute//5*5, second=0, microsecond=0)
        if self.boundary == boundary or monotonic()-self.last_bars < 3:
            return
        self.last_bars = monotonic()
        result = levels_and_close(self.gw.minutes(), now)
        if not result:
            self.reason = "等待完整分钟线"
            return
        low, high, close = result
        if self.stage == "long":
            self.boundary = boundary
            if close <= self.upper:
                self.exit_reason = "五分钟收盘止损"
                self.submit(False, self.exit_reason, now)
        else:
            if not self.fresh():
                self.reason = "等待新鲜盘口"
                return
            self.boundary = boundary
            decision = ("等待突破" if close <= high else
                        "卖一已达止盈价" if self.ask >= 2*high-low else "突破，检查下单条件")
            self.write_log(f"信号检查 {boundary:%H:%M} 美东 区间={low:g}–{high:g} "
                           f"收盘={close:g} 卖一={self.ask:g} {decision}")
            self.save(stage="flat", lower=low, upper=high, day=day, reason=decision)
            if close > high and self.ask < 2*high-low:
                self.submit(True, "五分钟收盘突破", now)
