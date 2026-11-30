from datetime import datetime
from time import monotonic

from futu import AuType, KLType, ModifyOrderOp, SubType, TrdEnv
from vnpy.event import Event
from vnpy.trader.constant import Status
from vnpy_futu import FutuGateway
from vnpy_futu.futu_gateway import STATUS_FUTU2VT
from vnpy_ctastrategy import APP_NAME

from strategies.nvda_opening_range import BOOK, GATEWAY, NAME, NY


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

    def process_orderbook(self, data):
        if data["code"] != "US.NVDA" or not data["Bid"] or not data["Ask"]:
            return
        # The parent tick combines book and quote timestamps. Use the book's own times.
        now = datetime.now(NY)
        try:
            stamps = [datetime.fromisoformat(data[key]).replace(tzinfo=NY)
                      for key in ("svr_recv_time_bid", "svr_recv_time_ask")]
        except (KeyError, ValueError, TypeError):
            return
        ages = [(now-s).total_seconds() for s in stamps]
        if min(ages) < -1 or max(ages) > 5:
            return
        bid, ask = data["Bid"][0][0], data["Ask"][0][0]
        self.event_engine.put(Event(BOOK, (bid, ask, monotonic()-max(0, max(ages)))))
        if min(len(data["Bid"]), len(data["Ask"])) >= 5:
            super().process_orderbook(data)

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
