from uuid import uuid4

from .models import EVENT_SUBMIT_FAILED, Notification


class OrderNotifications:
    def __init__(self, service, account, gateway="FUTU_PAPER", ttl=300):
        self.service = service
        self.account = account
        self.gateway = gateway
        self.ttl = ttl
        self.engine = None

    def attach(self, engine):
        if self.engine is not None:
            return
        from vnpy.trader.event import EVENT_ORDER
        engine.register(EVENT_ORDER, self.on_order)
        engine.register(EVENT_SUBMIT_FAILED, self.on_submit_failed)
        self.engine = engine

    def close(self):
        if self.engine is None:
            return
        from vnpy.trader.event import EVENT_ORDER
        self.engine.unregister(EVENT_ORDER, self.on_order)
        self.engine.unregister(EVENT_SUBMIT_FAILED, self.on_submit_failed)
        self.engine = None

    def on_order(self, event):
        try:
            order = event.data
            if order.gateway_name != self.gateway:
                return
            status = order.status.name
            labels = {"PARTTRADED": "部分成交", "ALLTRADED": "全部成交",
                      "CANCELLED": "撤单确认", "REJECTED": "券商拒单"}
            if status not in labels:
                return
            label = labels[status]
            direction = order.direction.value
            notification = Notification.create(
                ["SIMULATE", self.account, self.gateway, order.vt_orderid, status,
                 format(float(order.traded), ".12g")],
                f"模拟 · {order.vt_symbol} · {label}",
                f"{direction} 累计成交 {order.traded:g}/{order.volume:g}\n订单 {order.vt_orderid}",
                self.ttl, category="error" if status == "REJECTED" else "trade")
            self.service.publish(notification)
        except Exception as exc:
            self.service.report(f"order_event_{type(exc).__name__}")

    def on_submit_failed(self, event):
        try:
            data = event.data
            if data["gateway"] != self.gateway:
                return
            notification = Notification.create(
                ["SIMULATE", self.account, self.gateway, "submit_failed", data["attempt_id"]],
                f"模拟 · {data['symbol']} · 提交失败",
                f"{data['direction']} 数量 {data['volume']:g}\n{data['reason']}", self.ttl, category="error")
            self.service.publish(notification)
        except Exception as exc:
            self.service.report(f"submit_event_{type(exc).__name__}")


def sample_notification(sample_id=None, ttl=300):
    sample_id = sample_id or str(uuid4())
    return Notification.create(["TEST", sample_id], "测试 · NVDA · 模拟成交",
                               "仅通知测试，不下单。买入累计成交 1/1", ttl, category="test")
