from quant_trader.monitoring.runtime_log import setup
import logging

from datetime import datetime
from time import monotonic
from copy import copy
from math import isfinite

from futu import AuType, KLType, ModifyOrderOp, SubType, TrdEnv
from vnpy.event import Event
from vnpy.trader.constant import Status
from vnpy_futu import FutuGateway
from vnpy_futu.futu_gateway import STATUS_FUTU2VT
from vnpy_ctastrategy import APP_NAME

from quant_trader.strategies.nvda_opening_range import BOOK, GATEWAY, NAME, NY

class SdkErrors(logging.Handler):
    def emit(self, record):
        setup().handle(record)

logging.getLogger("FTFileLog").addHandler(SdkErrors(logging.WARNING))



class NvdaPaperGateway(FutuGateway):
    default_name = GATEWAY
    default_setting = {"地址": "127.0.0.1", "端口": 11111}

    def connect(self, setting):
        if self.trade_ctx:
            return
        super().connect({**setting, "市场": "US", "环境": TrdEnv.SIMULATE, "密码": ""})

    def send_order(self, req):
        if (self.env != TrdEnv.SIMULATE or req.vt_symbol != "NVDA.SMART" or
                req.volume != 1 or req.reference != f"{APP_NAME}_{NAME}"):
            self.write_log("仅允许 NVDA_ORB 的 1 股模拟委托")
            return ""
        return super().send_order(req)

    def subscribe(self, req):
        if req.vt_symbol != "NVDA.SMART":
            return
        ret, msg = self.quote_ctx.subscribe(["US.NVDA"], [SubType.K_1M, SubType.ORDER_BOOK, SubType.QUOTE])
        if ret:
            self.write_log(f"NVDA 行情订阅失败：{msg}")

    def process_quote(self, data):
        for _, row in data.iterrows():
            if row["code"] != "US.NVDA":
                continue
            try:
                stamp = datetime.fromisoformat(f"{row['data_date']} {row['data_time']}").replace(tzinfo=NY)
                tick = self.get_tick(row["code"])
                tick.datetime = stamp
                for target, source in (("last_price", "last_price"), ("open_price", "open_price"),
                                       ("high_price", "high_price"), ("low_price", "low_price"),
                                       ("pre_close", "prev_close_price"), ("volume", "volume")):
                    setattr(tick, target, float(row[source]))
                self.quote_stamp = stamp
                self.quote_received = monotonic()
                self.on_tick(copy(tick))
            except (ValueError, KeyError, TypeError) as exc:
                self.diagnostic(f"QUOTE_REJECT {exc}")

    def diagnostic(self, message):
        now = monotonic()
        if message != getattr(self, "_diagnostic", "") or now-getattr(self, "_diagnostic_at", 0) >= 60:
            self._diagnostic, self._diagnostic_at = message, now
            self.write_log(message)

    def process_orderbook(self, data):
        if data.get("code") != "US.NVDA":
            return
        try:
            bid, ask = float(data["Bid"][0][0]), float(data["Ask"][0][0])
            if not all(isfinite(x) for x in (bid, ask)) or not 0 < bid <= ask:
                raise ValueError("invalid bid/ask")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            self.diagnostic(f"BOOK_REJECT {exc}")
            return
        # US book server timestamps may be empty. Require a fresh US quote,
        # and use local book reception time, never pretend it is exchange time.
        now = monotonic()
        stamp = getattr(self, "quote_stamp", None)
        quote_age = (datetime.now(NY)-stamp).total_seconds() if stamp else float("inf")
        if not -1 <= quote_age <= 5 or now-getattr(self, "quote_received", 0) > 5:
            self.diagnostic("BOOK_WAIT fresh US quote required (<=5s)")
            return
        self.diagnostic("BOOK_OK US quote + local book reception; exchange book age unavailable")
        self.event_engine.put(Event(BOOK, (bid, ask, now)))
        tick = self.get_tick(data["code"])
        tick.bid_price_1, tick.ask_price_1 = bid, ask
        self.on_tick(copy(tick))

    @staticmethod
    def records(response):
        ret, data = response
        if ret:
            raise RuntimeError(str(data))
        return data.to_dict("records")

    def minutes(self):
        return self.records(self.quote_ctx.get_cur_kline("US.NVDA", 400, KLType.K_1M, AuType.NONE))

    def clear_to_send(self, expected_qty):
        args = dict(code="US.NVDA", trd_env=TrdEnv.SIMULATE, refresh_cache=True)
        positions = self.records(self.trade_ctx.position_list_query(**args))
        if sum(float(p["qty"]) for p in positions) != expected_qty:
            return False
        orders = self.records(self.trade_ctx.order_list_query(**args))
        terminal = {Status.CANCELLED, Status.REJECTED, Status.ALLTRADED}
        return all(STATUS_FUTU2VT.get(o["order_status"]) in terminal for o in orders)

    def process_order(self, data):
        for _, row in data.iterrows():
            if row["code"] == "US.NVDA" and float(row["dealt_qty"]) > 0:
                self.write_log(f"订单 {row['order_id']} {row['trd_side']} 累计成交 "
                               f"{row['dealt_qty']} 股，均价 {row['dealt_avg_price']}，"
                               f"券商更新时间 {row['updated_time']}")
        super().process_order(data)

    def order_state(self, oid):
        rows = self.records(self.trade_ctx.order_list_query(
            order_id=oid.split(".", 1)[1], code="US.NVDA", trd_env=TrdEnv.SIMULATE, refresh_cache=True))
        if rows:
            return STATUS_FUTU2VT.get(rows[0]["order_status"], Status.SUBMITTING), float(rows[0]["dealt_qty"])

    def cancel_by_id(self, oid):
        ret, msg = self.trade_ctx.modify_order(ModifyOrderOp.CANCEL, oid.split(".", 1)[1],
                                               0, 0, trd_env=TrdEnv.SIMULATE)
        if ret:
            self.write_log(f"撤单失败：{msg}")
